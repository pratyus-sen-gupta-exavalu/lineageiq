import { useEffect, useMemo, useState } from "react";
import { Copy, ExternalLink, Play } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@/components/ui/card";
import { Input, Textarea } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";

interface Param { name: string; in: string; required?: boolean; schema?: { default?: unknown; enum?: string[]; type?: string }; description?: string }
interface Op { method: string; path: string; summary: string; tag: string; params: Param[]; hasBody: boolean }

const METHOD_TONE: Record<string, string> = { get: "bg-emerald-100 text-emerald-800", post: "bg-blue-100 text-blue-800" };

export default function ApiConsolePage() {
  const [ops, setOps] = useState<Op[]>([]);
  const [sel, setSel] = useState<Op | null>(null);
  const [vals, setVals] = useState<Record<string, string>>({});
  const [body, setBody] = useState("");
  const [resp, setResp] = useState<{ status: number; ms: number; text: string; binary?: string } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    fetch("/api/openapi.json").then((r) => r.json()).then((spec) => {
      const out: Op[] = [];
      for (const [path, item] of Object.entries<Record<string, any>>(spec.paths)) {
        for (const [method, o] of Object.entries<any>(item)) {
          out.push({ method, path, summary: o.summary ?? "", tag: o.tags?.[0] ?? "other", params: o.parameters ?? [], hasBody: !!o.requestBody });
        }
      }
      setOps(out);
      setSel(out.find((o) => o.path === "/api/dashboard") ?? out[0] ?? null);
    });
  }, []);
  useEffect(() => {
    if (!sel) return;
    setVals(Object.fromEntries(sel.params.map((p) => [p.name, p.schema?.default != null ? String(p.schema.default) : ""])));
    setBody(sel.hasBody ? (sel.path.includes("/review/") ? '{"decision": "accept"}' : sel.path === "/api/refresh" ? '{"sample_matching": null}' : "{}") : "");
    setResp(null);
  }, [sel]);

  const url = useMemo(() => {
    if (!sel) return "";
    let p = sel.path;
    const q: string[] = [];
    for (const prm of sel.params) {
      const v = vals[prm.name];
      if (prm.in === "path") p = p.replace(`{${prm.name}}`, encodeURIComponent(v || `{${prm.name}}`));
      else if (v) q.push(`${prm.name}=${encodeURIComponent(v)}`);
    }
    return p + (q.length ? `?${q.join("&")}` : "");
  }, [sel, vals]);

  const send = async () => {
    if (!sel) return;
    setBusy(true);
    const t0 = performance.now();
    try {
      const r = await fetch(url, { method: sel.method.toUpperCase(), headers: sel.hasBody ? { "Content-Type": "application/json" } : undefined, body: sel.hasBody ? body : undefined });
      const ct = r.headers.get("content-type") ?? "";
      const ms = Math.round(performance.now() - t0);
      if (ct.includes("json")) { setResp({ status: r.status, ms, text: JSON.stringify(await r.json(), null, 2) }); }
      else { const b = await r.blob(); setResp({ status: r.status, ms, text: `Binary response (${ct}), ${b.size} bytes`, binary: URL.createObjectURL(b) }); }
    } catch (e) { setResp({ status: 0, ms: 0, text: String(e) }); } finally { setBusy(false); }
  };

  const base = typeof window !== "undefined" ? window.location.origin : "";
  const curl = sel ? `curl -X ${sel.method.toUpperCase()} "${base}${url}"` + (sel.hasBody ? ` -H "Content-Type: application/json" -d '${body.replace(/\n/g, "")}'` : "") + `\n# Databricks Apps: add -H "Authorization: Bearer <OAuth token>"` : "";
  const tags = [...new Set(ops.map((o) => o.tag))];

  return (
    <div className="grid gap-4 lg:grid-cols-[320px_1fr]">
      <Card>
        <CardHeader className="pb-2"><CardTitle className="text-sm">Endpoints</CardTitle><CardDescription>Read from the live OpenAPI spec</CardDescription></CardHeader>
        <CardContent className="space-y-3">
          {tags.map((t) => (
            <div key={t}><div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{t}</div>
              {ops.filter((o) => o.tag === t).map((o) => (
                <button key={o.method + o.path} onClick={() => setSel(o)} className={cn("mb-1 flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-xs hover:bg-accent", sel === o && "bg-accent")}>
                  <span className={cn("w-9 shrink-0 rounded px-1 py-0.5 text-center text-[10px] font-bold uppercase", METHOD_TONE[o.method] ?? "bg-slate-100")}>{o.method}</span>
                  <span className="truncate font-mono">{o.path.replace("/api", "")}</span></button>))}
            </div>))}
          <a href="/api/docs" target="_blank" rel="noreferrer" className="flex items-center gap-1.5 pt-1 text-xs text-muted-foreground hover:text-foreground"><ExternalLink className="h-3 w-3" />Open Swagger docs</a>
        </CardContent>
      </Card>

      {sel && (
        <div className="space-y-4">
          <Card>
            <CardHeader className="pb-3"><div className="flex items-center gap-2"><Badge className="uppercase">{sel.method}</Badge><code className="text-sm">{sel.path}</code></div><CardDescription>{sel.summary}</CardDescription></CardHeader>
            <CardContent className="space-y-3">
              {sel.params.length > 0 && <div className="grid gap-3 sm:grid-cols-2">{sel.params.map((p) => (
                <div key={p.name} className="space-y-1"><Label className="text-xs">{p.name}{p.required && <span className="text-red-600"> *</span>} <span className="font-normal text-muted-foreground">({p.in})</span></Label>
                  {p.schema?.enum ? <select value={vals[p.name] ?? ""} onChange={(e) => setVals({ ...vals, [p.name]: e.target.value })} className="h-9 w-full rounded-md border border-input bg-card px-2 text-sm"><option value="" />{p.schema.enum.map((v) => <option key={v}>{v}</option>)}</select>
                    : <Input value={vals[p.name] ?? ""} onChange={(e) => setVals({ ...vals, [p.name]: e.target.value })} placeholder={p.description ?? ""} />}</div>))}</div>}
              {sel.hasBody && <div className="space-y-1"><Label className="text-xs">JSON body</Label><Textarea value={body} onChange={(e) => setBody(e.target.value)} rows={3} /></div>}
              <div className="flex items-center gap-3"><Button onClick={send} disabled={busy}><Play />{busy ? "Sending…" : "Send request"}</Button><code className="truncate text-xs text-muted-foreground">{url}</code></div>
            </CardContent>
          </Card>
          {resp && (
            <Card><CardHeader className="flex-row items-center justify-between space-y-0 pb-2"><div className="flex items-center gap-2"><CardTitle className="text-sm">Response</CardTitle>
              <Badge variant={resp.status >= 200 && resp.status < 300 ? "success" : "destructive"}>{resp.status || "error"}</Badge><span className="text-xs text-muted-foreground">{resp.ms} ms</span></div>
              {resp.binary && <Button size="sm" variant="outline" asChild><a href={resp.binary} download="response">Download</a></Button>}</CardHeader>
              <CardContent><pre className="max-h-96 overflow-auto rounded-lg bg-slate-950 p-3 text-xs leading-relaxed text-slate-100">{resp.text}</pre></CardContent></Card>)}
          <Card><CardHeader className="flex-row items-center justify-between space-y-0 pb-2"><CardTitle className="text-sm">curl</CardTitle>
            <Button size="sm" variant="ghost" onClick={() => navigator.clipboard?.writeText(curl)}><Copy />Copy</Button></CardHeader>
            <CardContent><pre className="overflow-auto rounded-lg bg-secondary p-3 text-xs">{curl}</pre></CardContent></Card>
        </div>
      )}
    </div>
  );
}
