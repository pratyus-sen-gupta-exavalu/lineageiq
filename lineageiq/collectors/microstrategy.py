"""MicroStrategy metadata from this project's own extractor (collectors/extractors/mstr_extraction).

The extractor returns "sheets" (lists of row dicts keyed by the headers in mstr_sheet_schema). The `dataset_fields`
sheet lists every attribute and metric of every dataset (cube / report dataset) with the warehouse table and column it
reads; this module maps it onto LineageIQ's bi_tables / bi_columns so the tool lines up with Unity Catalog like any
other BI target. Needs the `mstrio-py` package and a MicroStrategy account that can read the project.
"""

from __future__ import annotations

import re

import pandas as pd

from ..config import Config
from .bi_file import frames


def _clean(part: str) -> str:
    return (part or "").strip().strip("[]`\"").lower()


def warehouse_table(raw: str, catalog: str = "", schema: str = "") -> str:
    """A warehouse table as MicroStrategy names it -> catalog.schema.table when it can be completed from the
    connection's catalog (and schema, when one schema is selected); "" when it cannot be tied to Unity Catalog."""
    parts = [_clean(p) for p in re.split(r"\.(?![^\[]*\])", raw or "") if _clean(p)]
    if len(parts) >= 3:
        return ".".join(parts[-3:])
    if len(parts) == 2 and catalog:
        return f"{_clean(catalog)}.{parts[0]}.{parts[1]}"
    if len(parts) == 1 and catalog and schema:
        return f"{_clean(catalog)}.{_clean(schema)}.{parts[0]}"
    return ""


def sheets_to_bi_rows(sheets: dict, catalog: str = "", schema: str = "", project: str = "") -> pd.DataFrame:
    """`dataset_fields` -> one row per field: grouped under the warehouse table it reads (a dataset reading several
    tables becomes one table per source table; fields with no known table stay under the dataset)."""
    owners = {str(d.get("Dataset ID") or "").upper(): d.get("Dataset Project") for d in (sheets.get("datasets") or [])}
    fields = sheets.get("dataset_fields") or []
    tables: dict[str, set[str]] = {}
    for f in fields:
        if f.get("Table"):
            tables.setdefault(str(f.get("Dataset ID") or ""), set()).add(str(f["Table"]))
    out = []
    for f in fields:
        did, dataset = str(f.get("Dataset ID") or ""), f.get("Dataset") or ""
        name = f.get("Object Name") or ""
        if not (dataset and name):
            continue
        tbl = f.get("Table") or ""
        many = len(tables.get(did, ())) > 1
        out.append({"container": owners.get(did.upper()) or project or "", "table_name": f"{dataset} / {tbl}" if tbl and many else dataset,
                    "column_name": name, "data_type": (f.get("Object Type") or "").lower(),
                    "source_table": warehouse_table(tbl, catalog, schema), "source_column": (f.get("Column") or "").lower()})
    return pd.DataFrame(out)


class MicroStrategyCollector:
    """Signs in with MSTR_URL / MSTR_USER / MSTR_PASSWORD (MSTR_LOGIN_MODE, default 1 = standard) and reads MSTR_PROJECT_ID."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    def collect(self) -> dict[str, pd.DataFrame]:
        from .extractors.mstr_extraction.orchestrator import extract_project_metadata

        c = self.cfg
        sheets = extract_project_metadata({"base_url": c.mstr_url, "username": c.mstr_user, "password": c.mstr_password,
                                           "project_id": c.mstr_project, "login_mode": int(c.mstr_login_mode or 1)})
        schema = c.uc_schemas[0] if len(c.uc_schemas) == 1 else ""
        return frames(c.other_name, sheets_to_bi_rows(sheets, c.uc_catalogs[0] if c.uc_catalogs else c.catalog, schema, "MicroStrategy"))


def list_projects(url: str, user: str, password: str, login_mode: str = "1") -> list[dict]:
    """The projects the account can see: [{id, name}], to check the connection and to pick a project."""
    from .extractors.mstr_discovery import discover_projects

    return discover_projects({"base_url": url, "username": user, "password": password, "login_mode": int(login_mode or 1)})
