"""Build lineage_nodes / lineage_edges from collected + stitched tables, and query them."""

from __future__ import annotations

import re

import networkx as nx
import pandas as pd

from . import overrides as O
from . import schema as S

TABLE_TYPES = {"oracle_table", "uc_table", "pbi_table", "pbi_dataset", "pbi_report", "bi_table", "bi_container"}
HUB_SOURCES = lambda: {S.SOURCE, "Databricks"}  # every other system is a BI / downstream tool fed from Databricks
_REF = re.compile(r"'?([A-Za-z0-9_ ]+)'?\[([^\]]+)\]")


def _level(node_type: str) -> str:
    return "table" if node_type in TABLE_TYPES else "column"


def build_graph(t: dict[str, pd.DataFrame]) -> tuple[pd.DataFrame, pd.DataFrame]:
    nodes: dict[str, dict] = {}
    edges: list[dict] = []

    def node(nid, ntype, system, name, parent=""):
        nodes.setdefault(nid, {"node_id": nid, "node_type": ntype, "system": system, "name": name, "parent_id": parent})

    def edge(src, tgt, rel, level, method="declared", conf=1.0, status=S.AUTO, reason="", group=""):
        edges.append({"source_node": src, "target_node": tgt, "relationship": rel, "level": level,
                      "method": method, "confidence": conf, "status": status, "reason": reason, "group_id": group})

    # Oracle
    for r in t["oracle_tables"].itertuples():
        node(S.oracle_table(r.schema_name, r.table_name), "oracle_table", S.SOURCE, f"{r.schema_name}.{r.table_name}")
    for r in t["oracle_columns"].itertuples():
        tid = S.oracle_table(r.schema_name, r.table_name)
        node(tid, "oracle_table", S.SOURCE, f"{r.schema_name}.{r.table_name}")
        node(S.oracle_col(r.schema_name, r.table_name, r.column_name), "oracle_column", S.SOURCE, r.column_name, tid)

    # Unity Catalog
    for r in t["uc_columns"].itertuples():
        tid = S.uc_table(r.table_fqn)
        node(tid, "uc_table", "Databricks", r.table_fqn.lower())
        node(S.uc_col(r.table_fqn, r.column_name), "uc_column", "Databricks", r.column_name.lower(), tid)

    # table-level: Lakeflow ingestion and UC lineage
    for m in t["ingestion_mapping"].itertuples():
        if "." in m.source_table:
            sch, tbl = m.source_table.split(".", 1)
            edge(S.oracle_table(sch, tbl), S.uc_table(m.target_table), "INGESTS_TO", "table")
    pairs = t["uc_lineage"][["source_table", "target_table"]].drop_duplicates()
    for r in pairs.itertuples():
        edge(S.uc_table(r.source_table), S.uc_table(r.target_table), "TRANSFORMS_TO", "table")

    # Power BI
    for r in t["pbi_dataset"].itertuples():
        node(S.pbi_dataset(r.dataset_id), "pbi_dataset", "Power BI", r.dataset_name)
    for r in t["pbi_tables"].itertuples():
        tid = S.pbi_table(r.dataset_id, r.table_name)
        node(tid, "pbi_table", "Power BI", r.table_name, S.pbi_dataset(r.dataset_id))
        edge(tid, S.pbi_dataset(r.dataset_id), "IN_DATASET", "table")
        if isinstance(r.source_table, str) and r.source_table:
            edge(S.uc_table(r.source_table), tid, "FEEDS", "table")
    measures: list[tuple] = []
    for r in t["pbi_columns"].itertuples():
        tid = S.pbi_table(r.dataset_id, r.table_name)
        is_m = str(r.is_measure).lower() == "true"
        node(S.pbi_col(r.dataset_id, r.table_name, r.column_name), "pbi_measure" if is_m else "pbi_column",
             "Power BI", r.column_name, tid)
        if is_m and isinstance(r.expression, str):
            measures.append((r.dataset_id, r.table_name, r.column_name, r.expression))
    for ds, tbl, name, expr in measures:
        for rt, rc in _REF.findall(expr):
            src = S.pbi_col(ds, rt.strip(), rc)
            if src in nodes:
                edge(src, S.pbi_col(ds, tbl, name), "DERIVES", "column", "expression", 1.0, S.AUTO,
                     f"Measure formula: {expr[:80]}")
    reports = {}
    for r in t["pbi_reports"].itertuples():
        reports[r.report_id] = r
        node(S.pbi_report(r.report_id), "pbi_report", "Power BI", r.report_name)
        if isinstance(r.dataset_id, str) and r.dataset_id:
            edge(S.pbi_dataset(r.dataset_id), S.pbi_report(r.report_id), "FEEDS", "table")
    for r in t["pbi_visual_columns"].itertuples():
        rep = reports.get(r.report_id)
        vid = S.pbi_visual(r.report_id, r.visual_id)
        node(vid, "pbi_visual", "Power BI", f"{r.visual_title or r.visual_id} ({r.page})", S.pbi_report(r.report_id))
        if rep is not None and isinstance(rep.dataset_id, str):
            src = S.pbi_col(rep.dataset_id, r.table_name, r.column_name)
            if src in nodes:
                edge(src, vid, "DISPLAYS_IN", "column", "declared", 1.0, S.AUTO)

    # other BI tools (Tableau, the configured other tool): container (data source) > table > column
    bi = t.get("bi_tables")
    if bi is not None:
        for r in bi.itertuples():
            cid, tid = S.bi_container(r.system, r.container), S.bi_table(r.system, r.container, r.table_name)
            node(cid, "bi_container", r.system, r.container)
            node(tid, "bi_table", r.system, r.table_name, cid)
            edge(tid, cid, "IN_DATASET", "table")
            if isinstance(r.source_table, str) and r.source_table:
                edge(S.uc_table(r.source_table), tid, "FEEDS", "table")
        for r in t["bi_columns"].itertuples():
            tid = S.bi_table(r.system, r.container, r.table_name)
            if tid in nodes:
                node(S.bi_col(r.system, r.container, r.table_name, r.column_name), "bi_column", r.system, r.column_name, tid)

    # stitched column links
    for r in t["lineage_column_map"].itertuples():
        for nid, ntype, sysn, label in (
            (r.source_node, None, r.source_system, r.source_column),
            (r.target_node, None, r.tgt_system, r.tgt_column),
        ):
            if nid not in nodes:
                node(nid, "uc_column", sysn, label)
        rel = "INGESTS_TO" if r.source_system == S.SOURCE else "TRANSFORMS_TO" if r.tgt_system in HUB_SOURCES() else "FEEDS"
        g = getattr(r, "group_id", "")
        edge(r.source_node, r.target_node, rel, "column", r.method, r.confidence, r.status, r.reason,
             g if isinstance(g, str) else "")

    # manual edits from the Lineage Explorer (see overrides.py)
    ov = O.frame(t.get("lineage_overrides"))
    for r in ov[ov.kind == O.RENAME].itertuples():
        if r.node_id in nodes and isinstance(r.value, str) and r.value.strip():
            nodes[r.node_id]["name"] = r.value.strip()
    for r in ov[ov.kind == O.ADD].itertuples():
        if r.source_node in nodes and r.target_node in nodes:
            edge(r.source_node, r.target_node,
                 O.relationship(nodes[r.source_node]["system"], nodes[r.target_node]["system"]), "column",
                 O.MANUAL, 1.0, S.ACCEPTED, r.note if isinstance(r.note, str) and r.note else "Added manually in the Lineage Explorer")
    gone = O.removed_pairs(ov)
    for e in edges:
        if (e["source_node"], e["target_node"]) in gone:
            e["status"], e["reason"] = S.REJECTED, "Removed manually in the Lineage Explorer"

    ndf = pd.DataFrame(nodes.values(), columns=S.TABLES["lineage_nodes"])
    edf = pd.DataFrame(edges, columns=S.TABLES["lineage_edges"]).drop_duplicates(
        subset=["source_node", "target_node", "relationship"], keep="last")
    return ndf, edf.reset_index(drop=True)


def to_networkx(nodes: pd.DataFrame, edges: pd.DataFrame, level: str, include_unreviewed: bool = False) -> nx.DiGraph:
    g = nx.DiGraph()
    for r in nodes.itertuples():
        if _level(r.node_type) == level or (level == "column" and r.node_type == "pbi_visual"):
            g.add_node(r.node_id, **r._asdict())
    live = {S.AUTO, S.ACCEPTED} | ({S.REVIEW} if include_unreviewed else set())
    for r in edges[edges.level == level].itertuples():
        if r.status in live and r.source_node in g and r.target_node in g:
            g.add_edge(r.source_node, r.target_node, **r._asdict())
    return g


def trace(g: nx.DiGraph, start: str, direction: str = "upstream") -> nx.DiGraph:
    keep = {start}
    if direction in ("upstream", "both"):
        keep |= nx.ancestors(g, start)
    if direction in ("downstream", "both"):
        keep |= nx.descendants(g, start)
    return g.subgraph(keep).copy()


_COLORS = {"Oracle": "#F5C6A5", "Databricks": "#BFD7EA", "Power BI": "#F6E58D", "Tableau": "#F8C9A0"}


def to_dot(g: nx.DiGraph, start: str | None = None) -> str:
    lines = ["digraph G {", "rankdir=LR;", 'node [shape=box, style="rounded,filled", fontname="Helvetica", fontsize=11];',
             'edge [fontname="Helvetica", fontsize=9, color="#666666"];']
    for nid, d in g.nodes(data=True):
        label = d["name"]
        if d.get("parent_id") and d["parent_id"] in g.nodes:
            label = f"{g.nodes[d['parent_id']]['name']}\\n{d['name']}"
        elif d.get("parent_id"):
            label = d["name"]
        pen = ', penwidth=3, color="#C0392B"' if nid == start else ""
        label = label.replace('"', "'")
        lines.append(f'"{nid}" [label="{label}\\n[{d["system"]}]", fillcolor="{_COLORS.get(d["system"], "#EEEEEE")}"{pen}];')
    for a, b, d in g.edges(data=True):
        conf = d.get("confidence", 1.0)
        lab = "" if d.get("method") in ("declared", "exact", "expression") and conf >= 1 else f'{d["method"]} {conf:.2f}'
        style = ', style="dashed"' if d.get("method") in ("rule", "ai", "sql-parse") else ""
        lines.append(f'"{a}" -> "{b}" [label="{lab}"{style}];')
    lines.append("}")
    return "\n".join(lines)


def end_to_end(nodes: pd.DataFrame, edges: pd.DataFrame) -> pd.DataFrame:
    """Every Power BI visual / column / measure with the Oracle source columns upstream of it."""
    g = to_networkx(nodes, edges, "column")
    meta = dict(zip(nodes.node_id, zip(nodes.node_type, nodes.name, nodes.parent_id, nodes.system)))
    name = {k: v[1] for k, v in meta.items()}
    rows = []
    for n, d in g.nodes(data=True):
        if d["node_type"] not in ("pbi_visual", "pbi_column", "pbi_measure"):
            continue
        parent = meta[n][2] or ""
        report = name.get(parent, "") if d["node_type"] == "pbi_visual" else ""
        visual = d["name"] if d["node_type"] == "pbi_visual" else ""
        item = "" if d["node_type"] == "pbi_visual" else f"{name.get(parent, '')}.{d['name']}"
        for a in nx.ancestors(g, n):
            if g.nodes[a]["system"] != S.SOURCE:
                continue
            path = nx.shortest_path(g, a, n)
            conf = min(g.edges[u, v]["confidence"] for u, v in zip(path, path[1:]))
            tbl = name.get(meta[a][2] or "", "")
            rows.append({"report": report, "visual": visual, "pbi_item": item, "source_system": S.SOURCE,
                         "source_table": tbl, "source_column": g.nodes[a]["name"], "hops": len(path) - 1,
                         "min_confidence": float(conf)})
    return pd.DataFrame(rows, columns=S.TABLES["lineage_end_to_end"])
