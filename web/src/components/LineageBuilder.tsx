import { useState } from "react";
import { ArrowLeft, ArrowRight, Check, CopyPlus, GitCommitVertical, Loader2, Save, Trash2, TriangleAlert, X } from "lucide-react";
import { api, type Job, type SessionInfo } from "@/lib/api";
import { useColors } from "@/lib/config";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { MapStep } from "@/components/MapStep";
import { GraphArea } from "@/components/GraphArea";
import { SystemName } from "@/components/mapping";

function Stepper({ status, tablesDone }: { status: "draft" | "preview" | "saved"; tablesDone: boolean }) {
  const at = status === "draft" ? (tablesDone ? 1 : 0) : status === "preview" ? 2 : 3;
  return (
    <ol className="flex items-center gap-1.5 text-xs">
      {["Map tables", "Map columns", "Preview", "Save"].map((l, i) => (
        <li key={l} className="flex items-center gap-1.5">
          {i > 0 && <span className={cn("h-px w-4", i <= at ? "bg-primary" : "bg-border")} />}
          <span className={cn("flex h-5 w-5 items-center justify-center rounded-full border text-[10px] font-semibold",
            i < at ? "border-primary bg-primary text-primary-foreground" : i === at ? "border-primary text-primary" : "text-muted-foreground")}>
            {i < at ? <Check className="h-3 w-3" /> : i + 1}</span>
          <span className={cn("whitespace-nowrap", i === at ? "font-semibold" : "text-muted-foreground")}>{l}</span>
        </li>))}
    </ol>
  );
}

/** Asks for the lineage name. Save: a new lineage's first version, or the next version of the one being edited
 *  (a changed name renames it). Save as: always a new lineage under the typed name; the original stays. */
function SaveDialog({ session, busy, onSave, onClose }: {
  session: SessionInfo; busy: boolean; onSave: (name: string, asNew: boolean) => void; onClose: () => void;
}) {
  const [name, setName] = useState(session.lineage_name);   // already named before mapping
  const ok = name.trim().length > 0;
  const copyName = !name.trim() || name.trim() === session.lineage_name ? `${session.lineage_name} (copy)` : name.trim();
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onMouseDown={(e) => e.target === e.currentTarget && !busy && onClose()}>
      <div className="w-full max-w-md rounded-xl border bg-card p-5 shadow-xl" role="dialog" aria-label="Save lineage">
        <div className="flex items-center justify-between"><div className="text-base font-semibold">Save lineage</div>
          <button className="rounded p-1 text-muted-foreground hover:bg-muted" onClick={onClose} disabled={busy} aria-label="Close"><X className="h-4 w-4" /></button></div>
        <p className="mt-1 text-xs text-muted-foreground">Stored in Databricks (append-only tables plus a JSON snapshot) and locked. Later changes are saved by editing it again.</p>
        <div className="mt-4 space-y-1.5">
          <Label htmlFor="lname" className="text-xs text-muted-foreground">Lineage name</Label>
          <Input id="lname" autoFocus value={name} onChange={(e) => setName(e.target.value)} maxLength={120} placeholder="e.g. Sales: Oracle to Databricks"
            onKeyDown={(e) => { if (e.key === "Enter" && ok && !busy) onSave(name.trim(), session.extends); }} />
          <div className="text-[11px] text-muted-foreground">Covers: {session.source || "Databricks"}<ArrowRight className="mx-1 inline h-3 w-3" />{session.target || "Databricks"}</div>
        </div>
        <div className="mt-5 flex flex-wrap justify-end gap-2">
          <Button variant="ghost" onClick={onClose} disabled={busy}>Cancel</Button>
          {!session.is_new && !session.extends && <Button variant="outline" disabled={busy || !ok} onClick={() => onSave(copyName, true)}
            title="Store this as a separate, new lineage; the one you are editing stays as it is"><CopyPlus />Save as new lineage</Button>}
          <Button disabled={busy || !ok} onClick={() => onSave(name.trim(), session.extends)}>{busy ? <Loader2 className="animate-spin" /> : <Save />}
            {session.is_new || session.extends ? "Save lineage" : `Save as version ${session.base_revision + 1}`}</Button>
        </div>
      </div>
    </div>
  );
}

/** Map tables -> Map columns -> Preview -> Save, for creating a lineage and for editing a saved one. */
export function LineageBuilder({ session, systems, version, job, onStarted, onChange, onDone }: {
  session: SessionInfo; systems: Record<string, string>; version: number; job: Job | undefined;
  onStarted: (j: Job) => void; onChange: () => void | Promise<void>; onDone: (text: string, lineageId?: string) => void;
}) {
  const colors = useColors();
  const [busy, setBusy] = useState(false);
  const [doing, setDoing] = useState<"" | "back" | "discard">("");   // which button was pressed, for its spinner
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const s = session;

  const run = async (fn: () => Promise<unknown>, what: "" | "back" | "discard" = "") => {
    setBusy(true); setDoing(what); setMsg(null);
    try { await fn(); await onChange(); } catch (e) { setMsg({ ok: false, text: String(e) }); } finally { setBusy(false); setDoing(""); }
  };
  const save = async (name: string, asNew: boolean) => {
    setBusy(true); setMsg(null);
    try {
      const r = await api.saveVersion(s.session_id, name, asNew);
      await onChange();   // the saved lineage is in the list before the dialog closes and the page moves on
      setSaving(false);
      onDone(asNew || s.is_new || s.extends ? `Saved “${r.name}” as a new lineage (${r.edges} links). It is in Saved lineage now.`
        : `Saved “${r.name}” as version ${r.revision} (${r.edges} links).`, r.lineage_id);
    } catch (e) { setMsg({ ok: false, text: String(e) }); } finally { setBusy(false); }
  };
  const discard = () => {
    if (!window.confirm(s.is_new ? `Discard the new lineage “${s.lineage_name}”? Nothing has been saved yet.`
      : `Discard your changes to “${s.lineage_name}”? The saved lineage stays as it is.`)) return;
    run(async () => { await api.discardSession(s.session_id); onDone(s.is_new ? "The new lineage was discarded." : "Your changes were discarded."); }, "discard");
  };

  const header = (
    <div className="flex flex-wrap items-center gap-2 px-0.5">
      <GitCommitVertical className="h-4 w-4 text-muted-foreground" /><span className="text-sm font-semibold">{s.lineage_name}</span>
      <Badge variant={s.status === "preview" ? "warning" : "secondary"} className="px-1.5 py-0">
        {s.status === "preview" ? "preview · not saved" : s.is_new || s.extends ? "new lineage" : `editing version ${s.base_revision}`}</Badge>
      <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
        {s.source && <><SystemName name={s.source} color={colors.system(s.source)} /><ArrowRight className="h-3 w-3" /></>}
        <SystemName name="Databricks" color={colors.system("Databricks")} />{s.target && <><ArrowRight className="h-3 w-3" />
        <SystemName name={s.target} color={colors.system(s.target)} /></>}</span>
    </div>);

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex w-fit max-w-full flex-wrap items-center gap-x-5 gap-y-1.5 rounded-lg border bg-card px-4 py-3">
          <Stepper status={s.status} tablesDone={s.pairs.every((p) => p.tables_approved)} />
        </div>
        {s.status === "preview" && <>
          <Button size="sm" variant="outline" disabled={busy} onClick={() => run(() => api.setStep(s.session_id, "draft"), "back")}>{doing === "back" ? <Loader2 className="animate-spin" /> : <ArrowLeft />}Back to mapping</Button>
          <Button size="sm" disabled={busy} onClick={() => setSaving(true)}><Save />Save lineage…</Button>
        </>}
        <Button size="sm" variant="ghost" className="ml-auto text-muted-foreground hover:text-red-600" disabled={busy} onClick={discard}>{doing === "discard" ? <Loader2 className="animate-spin" /> : <Trash2 />}Discard</Button>
      </div>
      {msg && <div className={cn("flex items-center justify-between gap-3 rounded-lg border px-4 py-3 text-sm", msg.ok ? "border-emerald-200 bg-emerald-50 text-emerald-900" : "border-red-200 bg-red-50 text-red-800")}>
        <span className="break-words">{msg.text}</span><button onClick={() => setMsg(null)} aria-label="Dismiss"><X className="h-4 w-4" /></button></div>}
      {s.status === "draft"
        ? <MapStep session={s} systems={systems} version={version} job={job} onStarted={onStarted} onChange={onChange} header={header} />
        : <>
            {header}
            <div className="flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
              <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0" />
              <span>Preview, not saved yet. In the column view you can still rename columns and add or remove links in the side panel. <b>Save lineage…</b> asks for its name, stores it in Databricks and locks it.</span>
            </div>
            <GraphArea version={version} scope={{ session: s.session_id }} />
          </>}
      {saving && <SaveDialog session={s} busy={busy} onSave={save} onClose={() => setSaving(false)} />}
    </div>
  );
}
