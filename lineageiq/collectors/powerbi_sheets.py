"""Power BI metadata from this project's own extractor (collectors/extractors/powerbi_extractor.py).

`extract_workspace_metadata` returns "sheets" (lists of row dicts with headers such as "Table Name"). This module
maps those sheets onto LineageIQ's pbi_* tables.

PowerBIExtractorCollector runs the extractor live against the Power BI REST API.
"""

from __future__ import annotations

import re

import pandas as pd

from ..config import Config
from ..schema import TABLES

_NATIVE_FROM = re.compile(r"\bfrom\s+`?([\w-]+)`?\.`?([\w-]+)`?\.`?([\w-]+)`?", re.I)


def _rows(sheets: dict, key: str) -> list[dict]:
    return sheets.get(key) or []


def _source_table(src: dict | None) -> str | None:
    """catalog.schema.table for Databricks sources; None for anything UC cannot see."""
    if not src or "databricks" not in str(src.get("Source Type") or "").lower():
        return None
    if src.get("Native SQL"):
        m = _NATIVE_FROM.search(src["Native SQL"])
        return ".".join(m.groups()).lower() if m else None
    obj = src.get("Object")
    if not obj or obj.startswith("("):
        return None
    return ".".join(p for p in (src.get("Database"), src.get("Schema"), obj) if p).lower()


def sheets_to_pbi_tables(sheets: dict) -> dict[str, pd.DataFrame]:
    """Map the extractor's Power BI sheets to LineageIQ's pbi_* tables."""
    datasets = [(d["Dataset ID"], d.get("Dataset Name"), d.get("Workspace ID")) for d in _rows(sheets, "datasets")]
    reports = [(r.get("Workspace ID"), r.get("Workspace"), r["Report ID"], r.get("Report Name"), r.get("Dataset ID"))
               for r in _rows(sheets, "reports")]

    sources = {(s["Dataset ID"], s["Table Name"]): s for s in _rows(sheets, "table_sources")}
    tables = [(t["Dataset ID"], t["Table Name"], _source_table(sources.get((t["Dataset ID"], t["Table Name"]))))
              for t in _rows(sheets, "dataset_tables")]

    cols = [(c["Dataset ID"], c["Table Name"], c["Column Name"], c.get("Data Type"), c.get("Source Column"),
             c.get("Expression"), "false") for c in _rows(sheets, "dataset_columns")]
    cols += [(m["Dataset ID"], m["Table Name"], m["Measure Name"], None, None, m.get("Expression"), "true")
             for m in _rows(sheets, "dataset_measures")]

    titles = {(v["Report ID"], v.get("Page Name"), v.get("Visual ID") or v.get("Visual Name")): v.get("Title") or v.get("Visual Type")
              for v in _rows(sheets, "visuals")}
    pages = {(p["Report ID"], p.get("Page Name")): p.get("Display Name") or p.get("Page Name") for p in _rows(sheets, "report_pages")}
    seen, visual_cols = set(), []
    for u in _rows(sheets, "field_usage"):
        vid = u.get("Visual ID") or u.get("Visual Name")
        row = (u["Report ID"], pages.get((u["Report ID"], u.get("Page Name")), u.get("Page Name")), vid,
               titles.get((u["Report ID"], u.get("Page Name"), vid)) or vid, u.get("Table Name"), u.get("Field Name"))
        if row[4] and row[5] and row not in seen:
            seen.add(row)
            visual_cols.append(row)

    mk = lambda name, data: pd.DataFrame(data, columns=TABLES[name])
    return {
        "pbi_dataset": mk("pbi_dataset", datasets), "pbi_reports": mk("pbi_reports", reports),
        "pbi_tables": mk("pbi_tables", tables), "pbi_columns": mk("pbi_columns", cols),
        "pbi_visual_columns": mk("pbi_visual_columns", visual_cols),
    }


def _merge(parts: list[dict]) -> dict:
    out: dict[str, list] = {}
    for sheets in parts:
        for k, v in sheets.items():
            out.setdefault(k, []).extend(v if isinstance(v, list) else [])
    return out


class PowerBIExtractorCollector:
    """Runs this project's own Power BI extractor (collectors/extractors/powerbi_extractor.py): datasets, tables, columns,
    measures, M sources and the fields each report visual uses. Signs in with a service principal when
    PBI_CLIENT_ID is set, otherwise with a device-code sign-in."""

    def __init__(self, cfg: Config, workspaces: list[str] | None = None) -> None:
        self.cfg = cfg
        self.workspaces = workspaces if workspaces is not None else cfg.pbi_workspaces

    def _config(self, px) -> dict:
        if self.cfg.pbi_client_id:
            return {"tenant_id": self.cfg.pbi_tenant_id, "client_id": self.cfg.pbi_client_id,
                    "client_secret": self.cfg.pbi_client_secret}
        return {"access_token": px.device_code_token(self.cfg.pbi_tenant_id or "organizations")}

    def collect(self) -> dict[str, pd.DataFrame]:
        from .extractors import powerbi_extractor as px

        conn = self._config(px)
        visible = px.discover_projects(conn)
        wanted = [w for w in visible if not self.workspaces or w["id"] in self.workspaces or w["name"] in self.workspaces]
        parts = [px.extract_workspace_metadata(conn, w["id"], workspace_name=w["name"]) for w in wanted]
        return sheets_to_pbi_tables(_merge(parts))
