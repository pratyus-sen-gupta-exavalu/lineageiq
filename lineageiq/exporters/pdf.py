"""PDF export: page 1 is the lineage diagram, the following pages list every link."""

from __future__ import annotations

import io

from xml.sax.saxutils import escape
from datetime import datetime, timezone

import networkx as nx

SYSTEM_COLORS = {"Oracle": "#F5C6A5", "Databricks": "#BFD7EA", "Power BI": "#F6E58D"}
MAX_DIAGRAM_NODES = 120  # beyond this, column level is drawn as tables so the diagram stays readable


def _layers(g: nx.DiGraph) -> list[list[str]]:
    """Left-to-right layers: longest path from a source, after dropping cycle edges."""
    dag = g.copy()
    while not nx.is_directed_acyclic_graph(dag):
        dag.remove_edge(*nx.find_cycle(dag)[0][:2])
    rank: dict[str, int] = {}
    for n in nx.topological_sort(dag):
        rank[n] = max((rank[p] + 1 for p in dag.predecessors(n)), default=0)
    for n in reversed(list(nx.topological_sort(dag))):  # pull nodes right, next to what they feed
        succ = [rank[s] for s in dag.successors(n)]
        if succ:
            rank[n] = max(rank[n], min(succ) - 1)
    layers: list[list[str]] = [[] for _ in range(max(rank.values(), default=-1) + 1)]
    for n, r in rank.items():
        layers[r].append(n)
    # barycenter ordering, two sweeps, to cut crossings
    pos = {n: i for layer in layers for i, n in enumerate(layer)}
    for _ in range(2):
        for layer in layers[1:]:
            layer.sort(key=lambda n: sum(pos[p] for p in dag.predecessors(n)) / max(1, dag.in_degree(n)))
            pos.update({n: i for i, n in enumerate(layer)})
    return layers


def _diagram_graph(sel) -> tuple[nx.DiGraph, dict[str, str], str]:
    g = nx.DiGraph()
    labels, note = {}, ""
    edges = list(sel.edges.itertuples())
    use_tables = sel.level == "column" and len(set(sel.edges.source_node) | set(sel.edges.target_node)) > MAX_DIAGRAM_NODES
    if use_tables:
        note = "Too many columns to draw one by one: the diagram groups them by table. The table below lists every column link."
    for r in edges:
        s, t = r.source_node, r.target_node
        if use_tables:
            s = (sel.parent(s) or {"node_id": s})["node_id"]
            t = (sel.parent(t) or {"node_id": t})["node_id"]
            if s == t:
                continue
        g.add_edge(s, t, dashed=r.method in ("rule", "ai", "sql-parse"))
    if sel.level == "table" and not sel.start:
        g.add_nodes_from(sel.nodes.node_id)
    for n in g.nodes:
        node = sel.node(n)
        p = sel.parent(n) if not use_tables else None
        labels[n] = f"{p['name'].rsplit('.', 1)[-1]}\n{node['name']}" if p is not None and sel.level == "column" else node["name"].rsplit(".", 1)[-1] if node["system"] == "Databricks" else node["name"]
    return g, labels, note


def _draw(sel) -> tuple[bytes, str]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

    g, labels, note = _diagram_graph(sel)
    if g.number_of_nodes() == 0:
        return b"", "No links in this selection."
    layers = _layers(g)
    bw, bh, gx, gy = 3.2, 0.9, 1.6, 0.35
    tall = max(len(layer) for layer in layers)
    width, height = len(layers) * (bw + gx), tall * (bh + gy)
    fig = plt.figure(figsize=(width + 0.3, height + 0.3))
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(-0.3, width)
    ax.set_ylim(-0.3, height)
    ax.set_aspect("equal")
    ax.axis("off")
    xy = {}
    for i, layer in enumerate(layers):
        off = (tall - len(layer)) * (bh + gy) / 2
        for j, n in enumerate(layer):
            x, y = i * (bw + gx), height - off - (j + 1) * (bh + gy)
            xy[n] = (x, y)
            system = sel.node(n)["system"]
            ax.add_patch(FancyBboxPatch((x, y), bw, bh, boxstyle="round,pad=0.02,rounding_size=0.12",
                                        fc=SYSTEM_COLORS.get(system, "#EEEEEE"), ec="#555555", lw=0.8))
            text = "\n".join((part if len(part) <= 32 else part[:31] + "…") for part in labels[n].split("\n"))
            ax.text(x + bw / 2, y + bh / 2 + 0.08, text, ha="center", va="center", fontsize=10)
            ax.text(x + bw / 2, y + 0.1, system, ha="center", va="bottom", fontsize=8, color="#555555")
    for a, b, d in g.edges(data=True):
        (x1, y1), (x2, y2) = xy[a], xy[b]
        ax.add_patch(FancyArrowPatch((x1 + bw, y1 + bh / 2), (x2, y2 + bh / 2), arrowstyle="-|>", mutation_scale=9,
                                     lw=0.8, color="#4d6d9a", ls="--" if d.get("dashed") else "-",
                                     connectionstyle="arc3,rad=0.0" if x2 > x1 else "arc3,rad=0.4"))
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=160)
    plt.close(fig)
    return buf.getvalue(), note


def render(sel) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A3, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    page = landscape(A3)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=page, leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm, title="LineageIQ lineage export")
    ss = getSampleStyleSheet()
    small = ss["BodyText"].clone("small", fontSize=7.5, leading=9)
    level = "Object (table) level" if sel.level == "table" else "Column level"
    scope = f"{dict(upstream='Upstream of', downstream='Downstream of', both='Upstream and downstream of')[sel.direction]} {escape(sel.label(sel.start))}" if sel.start else "Whole estate"
    story = [Paragraph("LineageIQ lineage", ss["Title"]),
             Paragraph(f"{level} &middot; {scope} &middot; {len(sel.edges)} links &middot; generated "
                       f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC", ss["BodyText"]), Spacer(1, 6)]

    png, note = _draw(sel)
    if png:
        from reportlab.lib.utils import ImageReader

        iw, ih = ImageReader(io.BytesIO(png)).getSize()
        maxw, maxh = page[0] - 24 * mm, page[1] - 50 * mm
        scale = min(maxw / iw, maxh / ih, 1.0)
        story.append(Image(io.BytesIO(png), width=iw * scale, height=ih * scale))
    if note:
        story += [Spacer(1, 4), Paragraph(note, small)]
    story.append(PageBreak())

    story.append(Paragraph("Links", ss["Heading2"]))
    head = ["Source", "Source system", "Target", "Target system", "Relationship", "Method", "Confidence", "Status"]
    data = [head] + [[Paragraph(escape(r["source"]), small), r["source_system"], Paragraph(escape(r["target"]), small),
                      r["target_system"], r["relationship"], r["method"],
                      "" if r["confidence"] is None else f"{r['confidence']:.2f}", r["status"]]
                     for r in sorted(sel.rows(), key=lambda r: (r["source"], r["target"]))]
    if len(data) == 1:
        data.append(["No links in this selection."] + [""] * 7)
    widths = [100 * mm, 26 * mm, 100 * mm, 26 * mm, 30 * mm, 22 * mm, 20 * mm, 26 * mm]
    t = Table(data, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2933")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#c8ccd0")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f6f8")]),
    ]))
    story.append(t)
    doc.build(story)
    return buf.getvalue()
