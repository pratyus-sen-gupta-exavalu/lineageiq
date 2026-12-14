"""Power BI Project (PBIP) collector: reads a semantic model and report saved as a PBIP folder.

Needs no Power BI access, so it can test UC -> Power BI stitching before a service principal exists,
and it reads exactly what Power BI Desktop saves:

    <name>.SemanticModel/model.bim        tables, columns (with sourceColumn), measures, M partitions
    <name>.Report/definition/pages/...    PBIR pages and visuals (which fields each visual uses)

TMDL semantic models (definition/*.tmdl) are not parsed; save the model as model.bim (the PBIP default
unless the TMDL preview is on).
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pandas as pd

from ..schema import TABLES
from .powerbi import parse_pbir_parts, parse_scan_result


def _logical_id(folder: Path) -> str:
    """The item's id from its .platform file (stable across saves), else the folder name."""
    plat = folder / ".platform"
    if plat.exists():
        try:
            return json.loads(plat.read_text(encoding="utf-8"))["config"]["logicalId"]
        except (KeyError, ValueError):
            pass
    return folder.name.rsplit(".", 1)[0]


def _text(v) -> str:
    return "\n".join(v) if isinstance(v, list) else (v or "")


def collect_definitions(models: list[tuple[str, str, dict]], reports: list[tuple[str, str, str | None, list[dict]]],
                        workspace_id: str, workspace_name: str) -> dict[str, pd.DataFrame]:
    """pbi_* tables from semantic-model definitions (id, name, model.bim "model" dict) and report
    definitions (id, name, dataset id, PBIR parts with base64 payloads). Shared by the PBIP and Fabric collectors."""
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


class PbipCollector:
    def __init__(self, path: str | Path, workspace: str = "pbip-local") -> None:
        self.root, self.workspace = Path(path), workspace

    def collect(self) -> dict[str, pd.DataFrame]:
        models, by_folder = [], {}
        for sm in sorted(self.root.rglob("*.SemanticModel")):
            bim = sm / "model.bim"
            if bim.exists():
                ds_id = _logical_id(sm)
                by_folder[sm.name] = ds_id
                models.append((ds_id, sm.name.rsplit(".", 1)[0], json.loads(bim.read_text(encoding="utf-8-sig"))["model"]))
        reports = []
        for rp in sorted(self.root.rglob("*.Report")):
            ds_id = None
            pbir = rp / "definition.pbir"
            if pbir.exists():
                ref = json.loads(pbir.read_text(encoding="utf-8")).get("datasetReference", {}).get("byPath", {}).get("path", "")
                ds_id = by_folder.get(Path(ref).name)
            parts = [{"path": f.relative_to(rp).as_posix(), "payload": base64.b64encode(f.read_bytes()).decode()}
                     for f in (rp / "definition").rglob("*.json")]
            reports.append((_logical_id(rp), rp.name.rsplit(".", 1)[0], ds_id, parts))
        return collect_definitions(models, reports, self.workspace, "Power BI Project (local)")
