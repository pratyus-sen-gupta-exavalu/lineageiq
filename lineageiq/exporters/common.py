"""Shared helpers for exporters: pick the live edges for a level/scope and describe each node."""

from __future__ import annotations

from dataclasses import dataclass, field

import networkx as nx
import pandas as pd

from .. import schema as S
from ..graph import to_networkx, trace

LEVELS = ("table", "column")
STRUCTURAL = {"IN_DATASET"}  # edges that only say "table belongs to dataset"


@dataclass
class Result:
    data: bytes
    filename: str
    mime: str
    notes: list[str] = field(default_factory=list)


@dataclass
class Asset:
    node_id: str
    kind: str  # table | column | other
    system: str
    path: list[str]  # container names, e.g. [catalog, schema] or [dataset]
    table: str
    column: str
    node_type: str
    label: str


def select(nodes: pd.DataFrame, edges: pd.DataFrame, level: str, start: str | None = None,
           direction: str = "both") -> tuple[pd.DataFrame, pd.DataFrame]:
    """Live edges of one level, optionally limited to the trace around `start`."""
    if level not in LEVELS:
        raise ValueError(f"level must be one of {LEVELS}")
    live = edges[(edges.level == level) & edges.status.isin(S.LIVE_STATUSES) & ~edges.relationship.isin(STRUCTURAL)]
    if start:
        g = nx.DiGraph()
        g.add_edges_from(zip(live.source_node, live.target_node))
        if start not in g:
            return nodes.iloc[0:0], live.iloc[0:0]
        keep = set(trace(g, start, direction).nodes)
        live = live[live.source_node.isin(keep) & live.target_node.isin(keep)]
    ids = set(live.source_node) | set(live.target_node)
    keep = set(ids)
    for _ in range(2):  # parents and grandparents (column -> table -> dataset) give the names their context
        keep |= set(nodes[nodes.node_id.isin(keep)].parent_id.dropna()) - {""}
    sub = nodes[nodes.node_id.isin(keep)]
    return sub.reset_index(drop=True), live.reset_index(drop=True)


def describe(nodes: pd.DataFrame) -> "callable":
    idx = {r["node_id"]: r for r in nodes.to_dict("records")}

    def d(nid: str) -> Asset:
        r = idx.get(nid)
        if r is None:
            return Asset(nid, "other", "", [], "", "", "", nid)
        ntype, system, name = r["node_type"], r["system"], r["name"]
        if ntype in ("oracle_table", "uc_table"):
            parts = name.split(".")
            return Asset(nid, "table", system, parts[:-1], parts[-1], "", ntype, name)
        if ntype in ("oracle_column", "uc_column"):
            parent = idx.get(r.get("parent_id") or "", {"name": ""})
            parts = parent["name"].split(".")
            return Asset(nid, "column", system, parts[:-1], parts[-1], name, ntype, f"{parent['name']}.{name}")
        if ntype == "pbi_table":
            ds = idx.get(r.get("parent_id") or "", {"name": ""})["name"]
            return Asset(nid, "table", system, [ds] if ds else [], name, "", ntype, f"{ds}/{name}" if ds else name)
        if ntype in ("pbi_column", "pbi_measure"):
            t = idx.get(r.get("parent_id") or "", {"name": "", "parent_id": ""})
            ds = idx.get(t.get("parent_id") or "", {"name": ""})["name"]
            return Asset(nid, "column", system, [ds] if ds else [], t["name"], name, ntype,
                         f"{ds}/{t['name']}.{name}")
        return Asset(nid, "other", system, [], "", name, ntype, name)

    return d
