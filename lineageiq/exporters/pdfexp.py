"""PDF: page 1 is the lineage diagram (layered, left to right); the following pages are the link table."""

from __future__ import annotations

import io
from datetime import datetime, timezone

import networkx as nx
from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .common import Result, describe

SYSTEM_FILL = {"Oracle": "#F5C6A5", "Databricks": "#BFD7EA", "Power BI": "#F6E58D"}
INFERRED = {"rule", "ai", "sql-parse", "data"}
MAX_NODES = 60


def _layers(g: nx.DiGraph) -> dict[str, int]:
    try:
        gens = list(nx.topological_generations(g))
        return {n: i for i, grp in enumerate(gens) for n in grp}
    except nx.NetworkXUnfeasible:
        depth: dict[str, int] = {}
        for n in nx.dfs_preorder_nodes(g):
            depth[n] = max((depth.get(p, -1) for p in g.predecessors(n)), default=-1) + 1
        return depth


def _diagram(g: nx.DiGraph, label, lines, width: float, height: float) -> Drawing:
    layer = _layers(g)
    cols: dict[int, list[str]] = {}
    for n, i in layer.items():
        cols.setdefault(i, []).append(n)
    for i in cols:
        cols[i].sort(key=lambda n: label(n))
    ncol = max(cols) + 1
    box_w = min(60 * mm, width / (ncol * 1.45)) if ncol else 60 * mm
    gap_x = (width - ncol * box_w) / max(ncol - 1, 1) if ncol > 1 else 0
    tallest = max(len(v) for v in cols.values())
    box_h = min(14 * mm, (height - 20 * mm) / (tallest * 1.5))
    gap_y = box_h * 0.5
    font = max(4.5, min(8, box_h / mm * 0.55))
    d = Drawing(width, height)
    pos: dict[str, tuple[float, float]] = {}
    for i, ns in cols.items():
        total = len(ns) * box_h + (len(ns) - 1) * gap_y
        y0 = (height - 8 * mm + total) / 2 - box_h
        for k, n in enumerate(ns):
            pos[n] = (i * (box_w + gap_x), y0 - k * (box_h + gap_y))
    for a, b, e in g.edges(data=True):
        (ax, ay), (bx, by) = pos[a], pos[b]
        x1, y1, x2, y2 = ax + box_w, ay + box_h / 2, bx, by + box_h / 2
        line = Line(x1, y1, x2, y2, strokeColor=colors.HexColor("#666666"), strokeWidth=0.7)
        if e.get("method") in INFERRED:
            line.strokeDashArray = [3, 2]
        d.add(line)
        d.add(Polygon([x2, y2, x2 - 3, y2 + 1.6, x2 - 3, y2 - 1.6], fillColor=colors.HexColor("#666666"),
                      strokeColor=colors.HexColor("#666666"), strokeWidth=0.2))
    for n, (x, y) in pos.items():
        data = g.nodes[n]
        d.add(Rect(x, y, box_w, box_h, rx=3, ry=3, fillColor=colors.HexColor(SYSTEM_FILL.get(data.get("system"), "#EEEEEE")),
                   strokeColor=colors.HexColor("#555555"), strokeWidth=0.6))
        l1, l2 = lines(n)
        maxc = max(8, int(box_w / (font * 0.5)))
        cut = lambda t: t if len(t) <= maxc else t[: maxc - 1] + "…"
        d.add(String(x + 3, y + box_h / 2 + font * 0.1, cut(l1), fontName="Helvetica-Bold", fontSize=font))
        d.add(String(x + 3, y + box_h / 2 - font * 1.0, cut(l2), fontName="Helvetica", fontSize=font * 0.85,
                     fillColor=colors.HexColor("#444444")))
    return d


def export(nodes, edges, level: str, cfg=None) -> Result:
    desc = describe(nodes)
    notes: list[str] = []
    e = edges
    g = nx.DiGraph()
    meta = {r["node_id"]: r for r in nodes.to_dict("records")}
    for r in e.itertuples():
        for nid in (r.source_node, r.target_node):
            g.add_node(nid, system=meta.get(nid, {}).get("system", ""))
        g.add_edge(r.source_node, r.target_node, method=r.method)
    if len(g) > MAX_NODES:
        keep = set(sorted(g.nodes, key=lambda n: -g.degree(n))[:MAX_NODES])
        g = g.subgraph(keep).copy()
        notes.append(f"diagram shows the {MAX_NODES} best-connected of {len(set(e.source_node) | set(e.target_node))} nodes; the table lists every link")

    def label(n: str) -> str:
        a = desc(n)
        return a.label if level == "column" and a.kind == "column" else (a.label or n)

    def lines(n: str) -> tuple[str, str]:
        a = desc(n)
        if a.kind == "column":
            return a.column, f"{a.table} · {a.system}"
        return (a.table or a.label), a.system

    page = landscape(A4)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=page, leftMargin=12 * mm, rightMargin=12 * mm, topMargin=12 * mm, bottomMargin=12 * mm,
                            title=f"LineageIQ {level}-level lineage")
    st = getSampleStyleSheet()
    small = st["BodyText"].clone("small", fontSize=7, leading=8.5)
    story = [Paragraph(f"LineageIQ: {level}-level lineage", st["Title"]),
             Paragraph(f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC · {len(e)} links · "
                       "dashed lines = inferred, solid = declared · colours: Oracle orange, Databricks blue, Power BI yellow", small),
             Spacer(1, 4 * mm)]
    aw, ah = page[0] - 24 * mm, page[1] - 24 * mm - 22 * mm
    story.append(_diagram(g, label, lines, aw, ah) if len(g) else Paragraph("No live links at this level.", st["BodyText"]))
    story.append(PageBreak())
    head = ["Source system", "Source", "Target system", "Target", "Relationship", "Method", "Conf.", "Status"]
    rows = [head]
    for r in e.itertuples():
        a, b = desc(r.source_node), desc(r.target_node)
        rows.append([Paragraph(x, small) for x in (a.system, a.label, b.system, b.label, r.relationship, r.method,
                                                   f"{r.confidence:.2f}", r.status)])
    widths = [24 * mm, 62 * mm, 24 * mm, 62 * mm, 28 * mm, 22 * mm, 13 * mm, 28 * mm]
    t = Table([[Paragraph(f"<b>{h}</b>", small) for h in head]] + rows[1:], colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8ECF1")),
                           ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#B0B7C3")),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F7F8FA")])]))
    story.append(t)
    doc.build(story)
    return Result(buf.getvalue(), f"lineageiq_lineage_{level}.pdf", "application/pdf", notes)
