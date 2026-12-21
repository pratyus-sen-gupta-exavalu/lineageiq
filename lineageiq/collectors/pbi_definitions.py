"""Turns Power BI semantic-model (TMSL) and report (PBIR) definitions into LineageIQ's pbi_* tables.

Used by the Fabric collector, which fetches those definitions from the Power BI / Fabric service.
"""

from __future__ import annotations

import pandas as pd

from ..schema import TABLES
from .powerbi import parse_pbir_parts, parse_scan_result


def _text(v) -> str:
    return "\n".join(v) if isinstance(v, list) else (v or "")


def collect_definitions(models: list[tuple[str, str, dict]], reports: list[tuple[str, str, str | None, list[dict]]],
                        workspace_id: str, workspace_name: str) -> dict[str, pd.DataFrame]:
    """pbi_* tables from semantic-model definitions (id, name, model.bim "model" dict) and report
    definitions (id, name, dataset id, PBIR parts with base64 payloads). Used by the Fabric collector."""
    datasets, source_cols = [], {}
    for ds_id, ds_name, model in models:
        tables = []
        for t in model.get("tables", []):
            if t.get("isHidden") and t["name"].startswith(("DateTableTemplate", "LocalDateTable")):
                continue
            for c in t.get("columns", []):
                if c.get("sourceColumn"):
                    source_cols[(ds_id, t["name"], c["name"])] = c["sourceColumn"]
            tables.append({
                "name": t["name"],
                "columns": [{"name": c["name"], "dataType": c.get("dataType"), "expression": _text(c.get("expression"))}
                            for c in t.get("columns", []) if c.get("type") != "rowNumber"],
                "measures": [{"name": m["name"], "expression": _text(m.get("expression"))} for m in t.get("measures", [])],
                "source": [{"expression": _text(p.get("source", {}).get("expression"))} for p in t.get("partitions", [])],
            })
        datasets.append({"id": ds_id, "name": ds_name, "tables": tables})

    visual_rows = []
    for rep_id, _, _, parts in reports:
        visual_rows += parse_pbir_parts(rep_id, parts)
    out = parse_scan_result({"workspaces": [{
        "id": workspace_id, "name": workspace_name, "datasets": datasets,
        "reports": [{"id": r[0], "name": r[1], "datasetId": r[2]} for r in reports]}]})
    cols = out["pbi_columns"]
    cols["source_column"] = [source_cols.get((r.dataset_id, r.table_name, r.column_name)) for r in cols.itertuples()]
    out["pbi_visual_columns"] = pd.DataFrame(visual_rows, columns=TABLES["pbi_visual_columns"])
    return out
