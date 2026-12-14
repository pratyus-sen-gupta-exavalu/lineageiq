"""JSON exports: property graph (canonical) and OpenLineage events, for one level."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pandas as pd

from ..export import openlineage_events


def _v(x):
    return None if x is None or (isinstance(x, float) and pd.isna(x)) or x == "" else x


def property_graph(sel) -> str:
    doc = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "level": sel.level,
        "scope": {"start": sel.start, "direction": sel.direction} if sel.start else {"start": None},
        "nodes": [{"id": r.node_id, "type": r.node_type, "system": r.system, "name": r.name,
                   "label": sel.label(r.node_id), "parent": _v(r.parent_id)} for r in sel.nodes.itertuples()],
        "edges": [{"source": r.source_node, "target": r.target_node, "relationship": r.relationship,
                   "level": r.level, "method": r.method, "confidence": _v(r.confidence), "status": r.status,
                   "reason": _v(r.reason)} for r in sel.edges.itertuples()],
    }
    return json.dumps(doc, indent=2, default=str)


def openlineage(sel) -> str:
    """OpenLineage needs table edges for jobs and column edges for facets, so it uses both levels
    of the edges whose endpoints fall in the selection."""
    return json.dumps(openlineage_events(sel.all_nodes, _both_levels(sel)), indent=2)


def _both_levels(sel) -> pd.DataFrame:
    if sel.level == "table":
        return sel.edges
    tables = set(sel.nodes.node_id)
    parent = dict(zip(sel.all_nodes.node_id, sel.all_nodes.parent_id))
    pairs = {(parent.get(r.source_node), parent.get(r.target_node)) for r in sel.edges.itertuples()}
    tbl = pd.DataFrame([{"source_node": s, "target_node": t, "relationship": "TRANSFORMS_TO", "level": "table",
                         "method": "derived", "confidence": 1.0, "status": "auto-accepted", "reason": ""}
                        for s, t in pairs if s in tables and t in tables and s != t],
                       columns=sel.edges.columns)
    return pd.concat([sel.edges, tbl], ignore_index=True)
