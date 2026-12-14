"""Export the lineage graph: property-graph JSON (canonical) and OpenLineage events."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pandas as pd

from . import schema as S


def property_graph_json(nodes: pd.DataFrame, edges: pd.DataFrame) -> str:
    live = edges[edges.status.isin(S.LIVE_STATUSES)]
    doc = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "nodes": [{"id": r.node_id, "type": r.node_type, "system": r.system, "name": r.name, "parent": r.parent_id or None}
                  for r in nodes.itertuples()],
        "edges": [{"source": r.source_node, "target": r.target_node, "relationship": r.relationship, "level": r.level,
                   "method": r.method, "confidence": r.confidence} for r in live.itertuples()],
    }
    return json.dumps(doc, indent=2)


def _ds(node_id: str) -> dict:
    system, _, name = node_id.partition(":")
    return {"namespace": system, "name": name}


def openlineage_events(nodes: pd.DataFrame, edges: pd.DataFrame, producer: str = "https://github.com/lineageiq") -> list[dict]:
    """One COMPLETE event per downstream table, with column-level lineage facets."""
    live = edges[edges.status.isin(S.LIVE_STATUSES)]
    tbl = live[(live.level == "table") & live.relationship.isin(["INGESTS_TO", "TRANSFORMS_TO", "FEEDS"])]
    col = live[live.level == "column"]
    parent = dict(zip(nodes.node_id, nodes.parent_id))
    now = datetime.now(timezone.utc).isoformat()
    events = []
    for target, grp in tbl.groupby("target_node"):
        fields: dict[str, dict] = {}
        for r in col.itertuples():
            if parent.get(r.target_node) == target:
                col_name = r.target_node.rsplit(".", 1)[-1]
                src_table = parent.get(r.source_node, "")
                fields.setdefault(col_name, {"inputFields": []})["inputFields"].append(
                    {**_ds(src_table), "field": r.source_node.rsplit(".", 1)[-1]})
        out = {**_ds(target), "facets": {"columnLineage": {
            "_producer": producer,
            "_schemaURL": "https://openlineage.io/spec/facets/1-0-1/ColumnLineageDatasetFacet.json",
            "fields": fields}}}
        events.append({
            "eventType": "COMPLETE", "eventTime": now, "producer": producer,
            "schemaURL": "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent",
            "run": {"runId": S.map_id(target, "run").ljust(32, "0")[:8] + "-0000-4000-8000-000000000000"},
            "job": {"namespace": "lineageiq", "name": f"to:{_ds(target)['name']}"},
            "inputs": [_ds(s) for s in grp.source_node], "outputs": [out],
        })
    return events
