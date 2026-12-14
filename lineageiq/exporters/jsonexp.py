from __future__ import annotations

import json

from ..export import property_graph_json
from .common import Result


def export(nodes, edges, level: str, cfg=None) -> Result:
    doc = json.loads(property_graph_json(nodes, edges))
    doc = {"level": level, **doc}
    return Result(json.dumps(doc, indent=2).encode(), f"lineageiq_lineage_{level}.json", "application/json")
