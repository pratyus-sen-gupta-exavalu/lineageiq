from __future__ import annotations

import json

import pandas as pd

from .. import schema as S
from ..export import openlineage_events
from .common import Result


def _with_table_edges(nodes: pd.DataFrame, edges: pd.DataFrame) -> pd.DataFrame:
    """OpenLineage events are per output table, so a column-level selection gets its table edges derived from it."""
    if (edges.level == "table").any():
        return edges
    parent = dict(zip(nodes.node_id, nodes.parent_id))
    rows = {}
    for r in edges[edges.level == "column"].itertuples():
        s, t = parent.get(r.source_node), parent.get(r.target_node)
        if s and t and s != t:
            rows.setdefault((s, t), {**r._asdict(), "source_node": s, "target_node": t, "level": "table", "relationship": "TRANSFORMS_TO"})
    extra = pd.DataFrame(list(rows.values())).reindex(columns=edges.columns) if rows else edges.iloc[0:0]
    return pd.concat([edges, extra], ignore_index=True)


def export(nodes, edges, level: str, cfg=None) -> Result:
    ev = openlineage_events(nodes, _with_table_edges(nodes, edges))
    return Result(json.dumps(ev, indent=2).encode(), f"lineageiq_openlineage_{level}.json", "application/json")
