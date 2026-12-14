"""Collibra: custom technical lineage, batch definition (metadata.json + lineage.json), as a zip.

Structure follows Collibra's batch examples: each endpoint is {nodes: [System, Database, Schema],
parent: Table, leaf: Column}. Table-level edges use a Table leaf with no parent (our reading of the format;
not tested against a Collibra instance). Asset-type UUIDs come from EXPORT_CONFIG -> "collibra" and default
to Collibra's standard ones.
"""

from __future__ import annotations

import io
import json
import zipfile

from ..config import Config
from .common import Result, describe

TYPE_UUIDS = {
    "System": "00000000-0000-0000-0000-000000031302", "Database": "00000000-0000-0000-0000-000000031006",
    "Schema": "00000000-0000-0000-0001-000400000002", "Table": "00000000-0000-0000-0000-000000031007",
    "Column": "00000000-0000-0000-0000-000000031008",
}


def _hierarchy(a, conf: dict) -> list[dict]:
    """System / Database / Schema nodes for an asset."""
    sysname = conf.get("system_names", {}).get(a.system, a.system)
    p = a.path
    if a.system == "Databricks":
        db, sch = (p[0], p[1]) if len(p) >= 2 else (p[0] if p else "default", "default")
    elif a.system == "Oracle":
        db, sch = conf.get("oracle_database", "ORCL"), (p[0] if p else "default")
    else:  # Power BI: dataset acts as database
        db, sch = (p[0] if p else "default"), "model"
    return [{"name": sysname, "type": "System"}, {"name": db, "type": "Database"}, {"name": sch, "type": "Schema"}]


def export(nodes, edges, level: str, cfg: Config | None = None) -> Result:
    conf = (cfg.export_config.get("collibra", {}) if cfg else {}) or {}
    d = describe(nodes)
    rows, skipped = [], 0
    for e in edges.itertuples():
        a, b = d(e.source_node), d(e.target_node)
        want = "table" if level == "table" else "column"
        if a.kind != want or b.kind != want:
            skipped += 1
            continue

        def end(x):
            out = {"nodes": _hierarchy(x, conf)}
            if level == "table":
                out["leaf"] = {"name": x.table, "type": "Table"}
            else:
                out["parent"] = {"name": x.table, "type": "Table"}
                out["leaf"] = {"name": x.column, "type": "Column"}
            return out

        rows.append({"src": end(a), "trg": end(b)})
    meta = {"version": 3, "application_name": "LineageIQ",
            "asset_types": {k: {"uuid": conf.get("asset_types", {}).get(k, v)} for k, v in TYPE_UUIDS.items()}}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("__CUSTOM-LINEAGE__/metadata.json", json.dumps(meta, indent=2))
        z.writestr("__CUSTOM-LINEAGE__/lineage.json", json.dumps(rows, indent=2))
    notes = [f"{skipped} edge(s) skipped (not {level}-to-{level})"] if skipped else []
    notes.append("Not tested against a Collibra instance; verify with the lineage harvester or Edge before relying on it")
    return Result(buf.getvalue(), f"lineageiq_collibra_{level}.zip", "application/zip", notes)
