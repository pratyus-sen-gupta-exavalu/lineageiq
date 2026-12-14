import { useMemo, useState } from "react";
import { Background, Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import dagre from "@dagrejs/dagre";
import { Database, FileBarChart, Table2 } from "lucide-react";
import type { Trace, TraceEdge } from "@/lib/api";
import { useColors, useConfig } from "@/lib/config";
import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

const W = 250, HEAD = 46, ROW = 26;

interface CardData extends Record<string, unknown> {
  name: string; system: string; type: string; rows: { id: string; name: string; type: string }[]; start: string;
  detail?: string; tables?: number;
}

function CardNode({ data }: NodeProps<Node<CardData>>) {
  const color = useColors().system(data.system);
  const Icon = data.type.includes("report") ? FileBarChart : data.type.includes("table") || data.type.includes("dataset") ? Table2 : Database;
  return (
    <div className="rounded-lg border bg-card shadow-sm" style={{ width: W, borderTop: `3px solid ${color}` }}>
      <div className="flex items-center gap-2 px-3" style={{ height: HEAD - 3 }}>
        <Icon className="h-4 w-4 shrink-0" style={{ color }} />
        <div className="min-w-0">
          <div className="truncate text-[13px] font-semibold leading-tight">{data.name}</div>
          <div className="truncate text-[10px] leading-tight text-muted-foreground" title={data.detail}>
            {data.type === "system" ? <>{data.detail || "connected"}{data.tables !== undefined && ` · ${data.tables} table${data.tables === 1 ? "" : "s"}`}</> : data.system}</div>
        </div>
        {!data.rows.length && <Handle id="card-t" type="target" position={Position.Left} className="!h-2 !w-2 !bg-slate-400" />}
        {!data.rows.length && <Handle id="card-s" type="source" position={Position.Right} className="!h-2 !w-2 !bg-slate-400" />}
      </div>
      {data.rows.map((r) => (
        <div key={r.id} className={cn("relative flex items-center border-t px-3 text-xs", r.id === data.start && "bg-amber-50 font-semibold")} style={{ height: ROW }}>
          <span className="truncate">{r.name}</span>
          {r.type.includes("measure") && <span className="ml-auto rounded bg-slate-100 px-1 text-[9px] text-slate-600">measure</span>}
          {r.type.includes("visual") && <span className="ml-auto rounded bg-slate-100 px-1 text-[9px] text-slate-600">visual</span>}
          <Handle id={`${r.id}|t`} type="target" position={Position.Left} className="!h-2 !w-2 !bg-slate-400" />
          <Handle id={`${r.id}|s`} type="source" position={Position.Right} className="!h-2 !w-2 !bg-slate-400" />
        </div>
      ))}
    </div>
  );
}
const nodeTypes = { card: CardNode };

export function LineageGraph({ trace, onEdge, height = 600 }: { trace: Trace; onEdge?: (e: TraceEdge | null) => void; height?: number }) {
  const [selected, setSelected] = useState<string | null>(null);
  const colors = useColors();
  const cfg = useConfig();

  const { nodes, edges } = useMemo(() => {
    const g = new dagre.graphlib.Graph();
    g.setGraph({ rankdir: "LR", nodesep: 24, ranksep: trace.cards.some((c) => c.type === "system") ? 160 : 80 });
    g.setDefaultEdgeLabel(() => ({}));
    const h = (c: Trace["cards"][number]) => HEAD + c.rows.length * ROW;
    trace.cards.forEach((c) => g.setNode(c.id, { width: W, height: h(c) }));
    trace.edges.forEach((e) => { if (e.source_card !== e.target_card) g.setEdge(e.source_card, e.target_card); });
    dagre.layout(g);
    const ns: Node<CardData>[] = trace.cards.map((c) => {
      const p = g.node(c.id);
      return { id: c.id, type: "card", position: { x: p.x - W / 2, y: p.y - h(c) / 2 }, draggable: true,
        data: { name: c.name, system: c.system, type: c.type, rows: c.rows, start: trace.start, detail: c.detail, tables: c.tables } };
    });
    const es: Edge[] = trace.edges.map((e, i) => {
      const inferred = colors.inferred(e.method);
      const hasRows = trace.level === "column";
      const sel = selected === `${i}`;
      return {
        id: `${i}`, source: e.source_card, target: e.target_card,
        sourceHandle: hasRows ? `${e.source}|s` : "card-s", targetHandle: hasRows ? `${e.target}|t` : "card-t",
        type: "default", animated: false,
        label: e.label ?? (inferred ? `${e.method} ${e.confidence.toFixed(2)}` : undefined),
        labelStyle: { fontSize: e.label ? 11 : 10, fill: "#475569", fontWeight: e.label ? 600 : 400 }, labelBgStyle: { fill: "#f8fafc" },
        style: { stroke: sel ? "#0f172a" : inferred ? "#d97706" : "#94a3b8", strokeWidth: sel ? 2.5 : 1.6, strokeDasharray: inferred ? "6 4" : undefined },
        markerEnd: { type: MarkerType.ArrowClosed, color: sel ? "#0f172a" : inferred ? "#d97706" : "#94a3b8", width: 16, height: 16 },
        data: e as unknown as Record<string, unknown>,
      };
    });
    return { nodes: ns, edges: es };
  }, [trace, selected, colors]);

  return (
    <div className="relative overflow-hidden rounded-xl border bg-card" style={{ height }}>
      <ReactFlow
        key={trace.start + trace.level + trace.cards.length}
        nodes={nodes} edges={edges} nodeTypes={nodeTypes} fitView fitViewOptions={{ padding: 0.08, maxZoom: 1.1 }}
        nodesConnectable={false} minZoom={0.15} proOptions={{ hideAttribution: true }}
        onEdgeClick={(_, e) => { setSelected(e.id); onEdge?.(e.data as unknown as TraceEdge); }}
        onPaneClick={() => { setSelected(null); onEdge?.(null); }}
      >
        <Background gap={20} color="#e2e8f0" />
        <Controls showInteractive={false} />
      </ReactFlow>
      <div className="pointer-events-none absolute left-3 top-3 flex gap-1.5">
        {cfg.systems.map(({ name: k, color: c }) => (
          <Badge key={k} variant="outline" className="bg-card/90 gap-1.5"><span className="h-2 w-2 rounded-full" style={{ background: c }} />{k}</Badge>
        ))}
        <Badge variant="outline" className="bg-card/90 gap-1.5"><span className="h-0 w-4 border-t-2 border-dashed border-amber-600" />inferred</Badge>
      </div>
    </div>
  );
}
