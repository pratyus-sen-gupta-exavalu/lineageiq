import { useEffect, useState } from "react";
import { ArrowRight, Eye, Loader2, Network, Pencil, Plus, Trash2 } from "lucide-react";
import { requestAdd } from "@/lib/addTo";
import { api, type Job, type LineageInfo, type SessionsDoc } from "@/lib/api";
import { useColors } from "@/lib/config";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { SystemName } from "@/components/mapping";
import { LineageBuilder } from "@/components/LineageBuilder";
import { LineageViewer } from "@/components/LineageViewer";

const fmt = (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "");

/** The connection's saved lineages: view, edit or delete each one. */
export default function SavedLineagePage({ doc, version, job, onStarted, onChange, goto, openId, onOpened }: {
  doc: SessionsDoc | null; version: number; job: Job | undefined; onStarted: (j: Job) => void; onChange: () => void | Promise<void>; goto: (tab: string) => void;
  openId?: string | null; onOpened?: () => void;   // a just-saved lineage to open straight in the explorer
}) {
  const colors = useColors();
  const [open, setOpen] = useState<string | null>(null);   // the lineage whose actions are shown
  const [viewing, setViewing] = useState<LineageInfo | null>(null);
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  useEffect(() => {
    const l = openId ? doc?.lineages.find((x) => x.lineage_id === openId && x.versions > 0) : null;
    if (l) { setViewing(l); setOpen(l.lineage_id); onOpened?.(); }
  }, [openId, doc]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!doc) return <div className="flex items-center justify-center gap-2 p-10 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />Loading lineages…</div>;
  const s = doc.session;
  const systems = doc.systems ?? {};
  const list = doc.lineages;

  const edit = async (l: LineageInfo) => {
    if (s?.lineage_id === l.lineage_id) { if (s.is_new) goto("create"); return; }
    setBusy(l.lineage_id); setMsg(null);
    try { await api.startSession({ lineage_id: l.lineage_id }); await onChange(); }
    catch (e) { setMsg({ ok: false, text: String(e).replace(/^Error: \d+ /, "") }); } finally { setBusy(""); }
  };
  const remove = async (l: LineageInfo) => {
    if (!window.confirm(`Delete the lineage “${l.name}”?\n\nIt disappears from the app. Its saved versions stay in the append-only Databricks tables as history.`)) return;
    setBusy(l.lineage_id); setMsg(null);
    try { await api.deleteLineage(l.lineage_id); await onChange(); setOpen(null); setMsg({ ok: true, text: `Deleted “${l.name}”.` }); }
    catch (e) { setMsg({ ok: false, text: String(e).replace(/^Error: \d+ /, "") }); } finally { setBusy(""); }
  };

  return (
    <div className="space-y-3">
      {msg && <div className={cn("flex items-center justify-between gap-3 rounded-lg border px-3 py-2 text-sm", msg.ok ? "border-emerald-200 bg-emerald-50 text-emerald-900" : "border-red-200 bg-red-50 text-red-800")}>
        <span className="break-words">{msg.text}</span><button onClick={() => setMsg(null)}>✕</button></div>}

      {s && !s.is_new && <LineageBuilder session={s} systems={systems} version={version} job={job} onStarted={onStarted} onChange={onChange}
        onDone={(text) => setMsg({ ok: true, text })} />}

      {doc.drift.length > 0 && <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">
        The last metadata refresh no longer finds {doc.drift.length} column(s) used in saved lineages (e.g. {doc.drift.slice(0, 3).join(", ")}). Saved versions never change: edit the lineage to correct its mappings.</div>}

      {!list.length ? (
        <div className="rounded-xl border border-dashed p-10 text-center">
          <Network className="mx-auto h-8 w-8 text-muted-foreground" />
          <div className="mt-2 text-sm font-semibold">No saved lineages for this connection</div>
          <div className="mt-1 text-xs text-muted-foreground">Create one: pick a source and a target system, map the tables and columns, preview, then save.</div>
          <Button className="mt-4" onClick={() => goto("create")}><Plus />Create lineage</Button>
        </div>
      ) : (
        <Card><CardContent className="divide-y p-0">
          {list.map((l) => {
            const on = open === l.lineage_id;
            const editing = s?.lineage_id === l.lineage_id;
            return (
              <div key={l.lineage_id} className={cn("group", on && "bg-muted/40")}>
                <button onClick={() => setOpen(on ? null : l.lineage_id)} className="flex w-full flex-wrap items-center gap-x-4 gap-y-1 px-3 py-2.5 text-left hover:bg-muted/60">
                  <span className="min-w-[180px] text-sm font-semibold">{l.name}</span>
                  <span className="inline-flex items-center gap-1.5 text-xs">
                    {l.source && <><SystemName name={l.source} detail={systems[l.source]} color={colors.system(l.source)} /><ArrowRight className="h-3 w-3 text-muted-foreground" /></>}
                    <SystemName name="Databricks" color={colors.system("Databricks")} />{l.target && <><ArrowRight className="h-3 w-3 text-muted-foreground" />
                    <SystemName name={l.target} detail={systems[l.target]} color={colors.system(l.target)} /></>}
                  </span>
                  <span className="ml-auto flex items-center gap-2 text-xs text-muted-foreground">
                    {editing && <Badge variant="warning" className="px-1.5 py-0">{l.versions ? "editing · not saved" : "draft · not saved"}</Badge>}
                    {l.versions > 0 && <span>{l.versions} version{l.versions > 1 ? "s" : ""} · {l.edges} links · saved {fmt(l.saved_at)}</span>}
                  </span>
                </button>
                <div className={cn("flex-wrap gap-2 px-3 pb-2.5 group-hover:flex group-focus-within:flex", on ? "flex" : "hidden")}>
                  <Button size="sm" variant="outline" disabled={!l.versions} onClick={() => setViewing(l)} title={l.versions ? "" : "Nothing saved yet"}><Eye />View lineage</Button>
                  <Button size="sm" variant="outline" disabled={!!busy || (!!s && !editing)} onClick={() => edit(l)}
                    title={s && !editing ? `Save or discard “${s.lineage_name}” first` : ""}>
                    {busy === l.lineage_id ? <Loader2 className="animate-spin" /> : <Pencil />}{editing ? (l.versions ? "Editing below" : "Continue building") : "Edit lineage"}</Button>
                  {l.versions > 0 && !l.draft && (!l.source || !l.target) && <Button size="sm" variant="outline" disabled={!!s}
                    title={`Add the missing ${l.source ? "target" : "source"} side. “${l.name}” stays as it is and the result is saved as a new lineage.`}
                    onClick={() => { requestAdd(l.lineage_id); goto("create"); }}><Plus />Add lineage</Button>}
                  <Button size="sm" variant="outline" className="text-red-700 hover:text-red-800" disabled={!!busy} onClick={() => remove(l)}><Trash2 />Delete lineage</Button>
                  {s && !editing && <span className="self-center text-xs text-muted-foreground">“{s.lineage_name}” is being edited: save or discard it before editing another lineage.</span>}
                </div>
              </div>);
          })}
        </CardContent></Card>
      )}

      {viewing && <LineageViewer lineage={viewing} systems={systems} version={version} onClose={() => setViewing(null)} />}
    </div>
  );
}
