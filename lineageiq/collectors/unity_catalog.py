"""Unity Catalog collector: information_schema, lineage system tables, Lakeflow Connect mapping."""

from __future__ import annotations

from typing import Callable

import pandas as pd

from ..config import Config


class UnityCatalogCollector:
    """`sql` runs a statement on a SQL warehouse and returns a DataFrame (DatabricksStore.query)."""

    def __init__(self, cfg: Config, sql: Callable[[str], pd.DataFrame], skip_schemas=("information_schema", "default")) -> None:
        self.cfg, self.sql, self.skip = cfg, sql, skip_schemas

    def _columns(self) -> pd.DataFrame:
        parts = []
        for cat in self.cfg.uc_catalogs:
            df = self.sql(
                "SELECT concat_ws('.', table_catalog, table_schema, table_name) AS table_fqn, column_name, "
                f"data_type, CAST(ordinal_position AS STRING) AS ordinal FROM `{cat}`.information_schema.columns "
                f"WHERE {self._where(cat)}"
            )
            parts.append(df)
        return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()

    def _where(self, cat: str) -> str:
        """Skip system schemas and LineageIQ's own metadata schema (its tables are not data lineage)."""
        own = f" AND table_schema <> {self.cfg.schema!r}" if cat == self.cfg.catalog else ""
        only = f" AND table_schema IN ({', '.join(repr(s) for s in self.cfg.uc_schemas)})" if self.cfg.uc_schemas else ""
        return f"table_schema NOT IN ({', '.join(repr(s) for s in self.skip)}){own}{only}"

    def _lineage(self) -> pd.DataFrame:
        # system.access.column_lineage: one row per observed read/write event
        return self.sql(
            "SELECT DISTINCT source_table_full_name AS source_table, source_column_name AS source_column, "
            "target_table_full_name AS target_table, target_column_name AS target_column "
            "FROM system.access.column_lineage "
            "WHERE source_table_full_name IS NOT NULL AND target_table_full_name IS NOT NULL"
        )

    def _view_sql(self) -> pd.DataFrame:
        parts = [
            self.sql(
                "SELECT concat_ws('.', table_catalog, table_schema, table_name) AS target_table, view_definition AS sql_text "
                f"FROM `{cat}`.information_schema.views WHERE view_definition IS NOT NULL AND {self._where(cat)}"
            )
            for cat in self.cfg.uc_catalogs
        ]
        return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()

    def _ingestion(self, oracle_tables: pd.DataFrame | None) -> pd.DataFrame:
        """Lakeflow Connect pipelines -> (source table, destination table). Verify field names
        against your databricks-sdk version; schema-level objects are expanded from oracle_tables."""
        rows = self._mapping_file()
        from databricks.sdk import WorkspaceClient

        w = WorkspaceClient()
        for p in w.pipelines.list_pipelines():
            spec = w.pipelines.get(p.pipeline_id).spec
            ing = getattr(spec, "ingestion_definition", None)
            if not ing:
                continue
            for obj in ing.objects or []:
                if obj.table:
                    t = obj.table
                    rows.append((S.SOURCE, f"{t.source_schema}.{t.source_table}",
                                 f"{t.destination_catalog}.{t.destination_schema}.{t.destination_table or t.source_table}", p.name))
                elif obj.schema and oracle_tables is not None:
                    s = obj.schema
                    for r in oracle_tables[oracle_tables.schema_name == s.source_schema].itertuples():
                        rows.append((S.SOURCE, f"{r.schema_name}.{r.table_name}",
                                     f"{s.destination_catalog}.{s.destination_schema}.{r.table_name}", p.name))
        return pd.DataFrame(rows, columns=["source_system", "source_table", "target_table", "pipeline_name"])

    def _mapping_file(self) -> list[tuple]:
        """Rows from INGESTION_MAPPING_FILE (CSV: source_system,source_table,target_table,pipeline_name)."""
        path = self.cfg.ingestion_mapping_file
        if not path:
            return []
        df = pd.read_csv(path, dtype=str).fillna("")
        return [(r.source_system or S.SOURCE, r.source_table, r.target_table, r.pipeline_name or "mapping file")
                for r in df.itertuples()]

    def collect(self, oracle_tables: pd.DataFrame | None = None) -> dict[str, pd.DataFrame]:
        return {
            "uc_columns": self._columns(),
            "uc_lineage": self._lineage(),
            "uc_sql_objects": self._view_sql(),
            "ingestion_mapping": self._ingestion(oracle_tables),
        }
