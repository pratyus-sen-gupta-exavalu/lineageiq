"""Any BI or downstream tool, described in a metadata file (CSV or JSON) instead of read through an API.

One row per column. Columns (header names, case-insensitive):
  container      grouping in the tool: data source, model, workbook, dashboard ... (optional: the file name)
  table_name     table / view / sheet inside the container (required)
  column_name    field name (required)
  data_type      optional
  source_table   Databricks table it reads, catalog.schema.table (optional; used as the declared table link)
  source_column  Databricks column it reads (optional; used as the declared column link)

JSON: a list of objects with the same keys, or {"columns": [...]}.
"""

from __future__ import annotations

import json
from pathlib import Path

from .. import guard

import pandas as pd

from .. import schema as S

KEYS = ["container", "table_name", "column_name", "data_type", "source_table", "source_column"]


def _read(path: Path) -> pd.DataFrame:
    if path.suffix.lower() == ".json":
        doc = json.loads(path.read_text(encoding="utf-8"))
        rows = doc.get("columns", []) if isinstance(doc, dict) else doc
        return pd.DataFrame(rows)
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def frames(system: str, rows: pd.DataFrame, default_container: str = "") -> dict[str, pd.DataFrame]:
    """Rows with KEYS -> {"bi_tables", "bi_columns"} for `system`."""
    df = rows.rename(columns={c: c.strip().lower() for c in rows.columns}).reindex(columns=KEYS).fillna("").astype(str)
    df = df.apply(lambda s: s.str.strip())
    df.loc[df.container == "", "container"] = default_container or system
    df = df[(df.table_name != "") & (df.column_name != "")]
    cols = df.assign(system=system).reindex(columns=S.TABLES["bi_columns"]).drop_duplicates(
        ["container", "table_name", "column_name"]).reset_index(drop=True)
    tbl = (df.assign(system=system).groupby(["system", "container", "table_name"], sort=False)["source_table"]
           .agg(lambda s: next((x for x in s if x), "")).reset_index())
    return {"bi_tables": tbl.reindex(columns=S.TABLES["bi_tables"]), "bi_columns": cols}


class BIFileCollector:
    def __init__(self, system: str, path: str) -> None:
        self.system = system
        self.path = guard.check_file(path) if guard.restricted() else Path(path)  # a shared deployment reads only its own files folder

    def collect(self) -> dict[str, pd.DataFrame]:
        if not self.path.exists():
            raise FileNotFoundError(f"{self.system} metadata file not found: {self.path}")
        return frames(self.system, _read(self.path), self.path.stem)
