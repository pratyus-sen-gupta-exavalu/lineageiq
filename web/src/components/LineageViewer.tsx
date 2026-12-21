import { useEffect, useState } from "react";
import { ArrowRight, Maximize2, Minimize2, X } from "lucide-react";
import { api, type LineageInfo, type VersionInfo } from "@/lib/api";
import { useColors } from "@/lib/config";
import { cn } from "@/lib/utils";
import { GraphArea } from "@/components/GraphArea";
import { SystemName } from "@/components/mapping";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

const fmt = (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "");

/** A saved lineage in a large window: maximise it to the whole screen, close it with ✕ (or Esc). */
export function LineageViewer({ lineage, systems, version, onClose }: {
  lineage: LineageInfo; systems: Record<string, string>; version: number; onClose: () => void;
}) {
  const colors = useColors();
  const [max, setMax] = useState(false);
  const [versions, setVersions] = useState<VersionInfo[]>([]);
  const [pick, setPick] = useState<number | null>(lineage.latest_version);

  useEffect(() => {
    let live = true;
    api.versions(lineage.lineage_id).then((v) => { if (live) setVersions(v); }).catch(() => { if (live) setVersions([]); });
    return () => { live = false; };
  }, [lineage.lineage_id, version]);
  useEffect(() => {
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [onClose]);
  const cur = versions.find((v) => v.version === pick);

  return (
    <div className={cn("fixed inset-0 z-50 flex bg-black/40", max ? "p-0" : "p-6")} onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={cn("flex w-full flex-col bg-card shadow-2xl", max ? "rounded-none" : "rounded-xl border")} role="dialog" aria-label={`Lineage ${lineage.name}`}>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b px-4 py-2">
          <div className="min-w-0">
            <div className="truncate text-base font-semibold">{lineage.name}</div>
            <div className="flex items-center gap-1 text-xs text-muted-foreground">
              {lineage.source && <><SystemName name={lineage.source} detail={systems[lineage.source]} color={colors.system(lineage.source)} /><ArrowRight className="h-3 w-3" /></>}
              <SystemName name="Databricks" detail={systems.Databricks} color={colors.system("Databricks")} />{lineage.target && <><ArrowRight className="h-3 w-3" />
              <SystemName name={lineage.target} detail={systems[lineage.target]} color={colors.system(lineage.target)} /></>}
            </div>
          </div>
          {versions.length > 0 && <div className="flex items-center gap-2">
            <Select value={String(pick ?? "")} onValueChange={(v) => setPick(Number(v))}>
              <SelectTrigger className="h-8 w-40"><SelectValue /></SelectTrigger>
              <SelectContent>{versions.map((v) => <SelectItem key={v.version} value={String(v.version)}>Version {v.revision}{v.version === lineage.latest_version ? " (latest)" : ""}</SelectItem>)}</SelectContent>
            </Select>
            {cur && <span className="text-xs text-muted-foreground">saved {fmt(cur.saved_at)}{cur.saved_by ? ` by ${cur.saved_by}` : ""} · {cur.edges} links · read-only</span>}
          </div>}
          <div className="ml-auto flex items-center gap-1">
            <button className="rounded p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground" onClick={() => setMax((m) => !m)}
              title={max ? "Restore" : "Maximise"} aria-label={max ? "Restore" : "Maximise"}>{max ? <Minimize2 className="h-4 w-4" /> : <Maximize2 className="h-4 w-4" />}</button>
            <button className="rounded p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground" onClick={onClose} title="Close" aria-label="Close"><X className="h-4 w-4" /></button>
          </div>
        </div>
        <div className="min-h-0 flex-1 p-3">
          {pick ? <GraphArea version={version} scope={{ version: pick }} height={max ? window.innerHeight - 130 : window.innerHeight - 190} /> : null}
        </div>
      </div>
    </div>
  );
}
