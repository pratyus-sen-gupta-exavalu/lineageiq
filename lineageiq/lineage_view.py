"""Databricks-style interactive lineage graph for Streamlit: table cards, column lists, transform nodes."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from . import schema as S

_TEMPLATE = Path(__file__).with_name("lineage_graph.html")
CARD_TYPES = {"oracle_table", "uc_table", "pbi_table", "pbi_report", "bi_table"}  # datasets / data sources fold into their tables
CONTAINERS = {"pbi_dataset", "bi_container"}

_VIA = {  # relationship -> (transform node label, icon)
    "INGESTS_TO": ("Ingestion pipeline", "pipeline"),
    "TRANSFORMS_TO": ("Transformation", "dots"),
    "FEEDS": ("BI import", "dots"),
    "DISPLAYS_IN": ("Report visuals", "dots"),
}


def _s(v) -> str:
    return "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v)


def cardinality(n_sources: int, n_targets: int) -> str:
    if n_sources <= 1:
        return "1:1" if n_targets <= 1 else "1:N"
    return "N:1" if n_targets <= 1 else "N:M"


def build_payload(nodes: pd.DataFrame, edges: pd.DataFrame, tables: dict[str, pd.DataFrame],
                  include_review: bool = False) -> dict:
    """tables: collected tables (store.read) used for column types, view names, workspaces and pipelines."""
    live = {S.AUTO, S.ACCEPTED} | ({S.REVIEW} if include_review else set())
    nd = {r["node_id"]: r for r in nodes.to_dict("records")}

    dtypes: dict[str, str] = {}
    for r in tables.get("uc_columns", pd.DataFrame()).itertuples():
        dtypes[S.uc_col(r.table_fqn, r.column_name)] = _s(r.data_type)
    for r in tables.get("oracle_columns", pd.DataFrame()).itertuples():
        dtypes[S.oracle_col(r.schema_name, r.table_name, r.column_name)] = _s(r.data_type)
    for r in tables.get("pbi_columns", pd.DataFrame()).itertuples():
        dtypes[S.pbi_col(r.dataset_id, r.table_name, r.column_name)] = _s(r.data_type)
    for r in tables.get("bi_columns", pd.DataFrame(columns=S.TABLES["bi_columns"])).itertuples():
        dtypes[S.bi_col(r.system, r.container, r.table_name, r.column_name)] = _s(r.data_type)
    views = {S.uc_table(t) for t in tables.get("uc_sql_objects", pd.DataFrame(columns=["target_table"])).target_table.dropna()}
    workspaces = {S.pbi_report(r.report_id): _s(r.workspace_name)
                  for r in tables.get("pbi_reports", pd.DataFrame(columns=["report_id", "workspace_name"])).itertuples()}
    pipelines = {(S.oracle_table(*r.source_table.split(".", 1)), S.uc_table(r.target_table)): _s(r.pipeline_name)
                 for r in tables.get("ingestion_mapping", pd.DataFrame(columns=["source_table", "target_table", "pipeline_name"])).itertuples()
                 if isinstance(r.source_table, str) and "." in r.source_table}

    cards: dict[str, dict] = {}
    for nid, n in nd.items():
        t = n["node_type"]
        if t not in CARD_TYPES:
            continue
        name = _s(n["name"])
        if t == "uc_table":
            sub, _, title = name.rpartition(".")
            card = dict(title=title, subtitle=sub, system="Databricks",
                        kind="View" if nid in views else "Table", chip="View" if nid in views else "Table",
                        icon="view" if nid in views else "table")
        elif t == "oracle_table":
            sub, _, title = name.rpartition(".")
            card = dict(title=title, subtitle=f"{S.SOURCE} · {sub}", system=S.SOURCE, kind=f"{S.SOURCE} table", chip="Table", icon="db")
        elif t == "bi_table":
            ds = nd.get(_s(n["parent_id"]), {})
            system = _s(n["system"])
            card = dict(title=name, subtitle=_s(ds.get("name")) or system, system=system,
                        kind=f"{system} table", chip="Data source", icon="globe")
        elif t == "pbi_table":
            ds = nd.get(_s(n["parent_id"]), {})
            card = dict(title=name, subtitle=_s(ds.get("name")) or "Semantic model", system="Power BI",
                        kind="Power BI table", chip="Semantic model", icon="globe")
        else:
            card = dict(title=name, subtitle=workspaces.get(nid) or "Power BI", system="Power BI",
                        kind="Power BI report", chip="Report", icon="report")
        cards[nid] = dict(id=nid, cols=[], **card)

    owner: dict[str, str] = {}
    for nid, n in nd.items():
        if n["node_type"] in CARD_TYPES or n["node_type"] in CONTAINERS:
            continue
        pid = _s(n["parent_id"]) or nid.rsplit(".", 1)[0]
        if pid not in cards:
            continue
        owner[nid] = pid
        kind = {"pbi_measure": "measure", "pbi_visual": "visual"}.get(n["node_type"], "column")
        cards[pid]["cols"].append(dict(id=nid, name=_s(n["name"]), dtype=dtypes.get(nid, ""), kind=kind))

    col_edges, links = [], {}

    def link(s, t, rel):
        if s in cards and t in cards and s != t:
            key = (s, t)
            if key not in links:
                label, icon = _VIA.get(rel, ("Lineage", "dots"))
                if rel == "INGESTS_TO" and pipelines.get(key):
                    label = pipelines[key]
                if rel == "FEEDS":
                    label = f"{cards[t]['system']} import"
                links[key] = dict(s=s, t=t, rel=rel, label=label, icon=icon)

    for e in edges.to_dict("records"):
        if e["status"] not in live:
            continue
        s, t = e["source_node"], e["target_node"]
        if e["level"] == "column":
            if s in owner and t in owner:
                col_edges.append(dict(s=s, t=t, method=_s(e["method"]), conf=float(e["confidence"] or 0),
                                      reason=_s(e["reason"]), review=e["status"] == S.REVIEW, g=_s(e.get("group_id"))))
                link(owner[s], owner[t], e["relationship"])
        else:
            link(s, t, e["relationship"])

    # a report with no visual-level usage still depends on every table of its dataset
    by_ds: dict[str, list[str]] = {}
    for nid, n in nd.items():
        if n["node_type"] == "pbi_table":
            by_ds.setdefault(_s(n["parent_id"]), []).append(nid)
    fed = {t for (_, t) in links}
    for e in edges.to_dict("records"):
        if e["relationship"] == "FEEDS" and e["target_node"] in cards and e["target_node"] not in fed:
            for tbl in by_ds.get(e["source_node"], []):
                link(tbl, e["target_node"], "DISPLAYS_IN")

    # mapping type of each edge's IntelliMap group: 1:1, 1:N, N:1 or N:M
    members: dict[str, tuple[set, set]] = {}
    for e in col_edges:
        if e["g"]:
            m = members.setdefault(e["g"], (set(), set()))
            m[0].add(e["s"]), m[1].add(e["t"])
    for e in col_edges:
        m = members.get(e["g"])
        e["card"] = cardinality(len(m[0]), len(m[1])) if m else "1:1"

    for c in cards.values():
        c["cols"].sort(key=lambda k: (k["kind"] != "column", k["name"].lower()))
    return {"cards": list(cards.values()), "links": list(links.values()), "colEdges": col_edges}


FULL_VIEW_MAX_CARDS = 40


def default_focus(payload: dict) -> str | None:
    """None (the whole graph, source to report) when it is small enough to read; else the busiest card."""
    if len(payload["cards"]) <= FULL_VIEW_MAX_CARDS:
        return None
    deg: dict[str, int] = {}
    for l in payload["links"]:
        deg[l["s"]] = deg.get(l["s"], 0) + 1
        deg[l["t"]] = deg.get(l["t"], 0) + 1
    sys_rank = {"Databricks": 0, S.SOURCE: 1, "Power BI": 2, "Tableau": 3}
    best = sorted(payload["cards"], key=lambda c: (-deg.get(c["id"], 0), sys_rank.get(c["system"], 3), c["title"]))
    return best[0]["id"] if best else None


def render_html(payload: dict, focus: str | None, depth: int = 1) -> str:
    # metadata is untrusted: escaping "<" keeps any value from closing the <script>; the page renders it as text
    data = json.dumps({**payload, "focus": focus, "depth": depth}).replace("<", "\\u003c")
    return _TEMPLATE.read_text(encoding="utf-8").replace("__LINEAGE_DATA__", data)
