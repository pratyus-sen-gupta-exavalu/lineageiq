"""Table definitions for the lineage_metadata schema, and node-id helpers."""

from __future__ import annotations

import hashlib

# table name -> ordered column names (all STRING unless listed in DOUBLE_COLUMNS)
TABLES: dict[str, list[str]] = {
    # collected: Oracle
    "oracle_tables": ["schema_name", "table_name", "object_type"],
    "oracle_columns": ["schema_name", "table_name", "column_name", "data_type", "nullable"],
    "oracle_keys": [
        "constraint_name", "constraint_type", "schema_name", "table_name",
        "column_name", "ref_table", "ref_column",
    ],
    # collected: Lakeflow Connect + Unity Catalog
    "ingestion_mapping": ["source_system", "source_table", "target_table", "pipeline_name"],
    "uc_columns": ["table_fqn", "column_name", "data_type", "ordinal"],
    "uc_lineage": ["source_table", "source_column", "target_table", "target_column"],
    "uc_sql_objects": ["target_table", "sql_text"],
    # collected: Power BI
    "pbi_reports": ["workspace_id", "workspace_name", "report_id", "report_name", "dataset_id"],
    "pbi_dataset": ["dataset_id", "dataset_name", "workspace_id"],
    "pbi_tables": ["dataset_id", "table_name", "source_table"],
    "pbi_columns": [
        "dataset_id", "table_name", "column_name", "data_type",
        "source_column", "expression", "is_measure",
    ],
    "pbi_visual_columns": [
        "report_id", "page", "visual_id", "visual_title", "table_name", "column_name",
    ],
    # stitched
    "lineage_column_map": [
        "map_id", "source_node", "target_node", "source_system", "source_table",
        "source_column", "tgt_system", "tgt_table", "tgt_column",
        "method", "confidence", "status", "reason", "group_id",
    ],
    "lineage_review_queue": ["map_id", "source_node", "target_node", "confidence", "reason", "decision"],
    # lineage built two systems at a time (pairs.py): one row per pair, and its mappings (the IntelliMap)
    # collected: other BI tools (Tableau, or any tool described in a metadata file), one model for all:
    # container = Tableau data source / workbook (or the file's grouping), source_* = the Databricks table/column read
    "bi_tables": ["system", "container", "table_name", "source_table"],
    "bi_columns": ["system", "container", "table_name", "column_name", "data_type", "source_column"],
    "lineage_pairs": ["pair_id", "source_system", "target_system", "status", "generated_at", "approved_at",
                      "suggested_count", "approved_count", "note"],
    "lineage_pair_mappings": [
        "pair_id", "map_id", "source_node", "target_node", "source_system", "source_table", "source_column",
        "tgt_system", "tgt_table", "tgt_column", "method", "confidence", "reason", "suggested_status",
        "selected", "approved", "origin",
    ],
    # lineage sessions (sessions.py): map -> preview -> save; a saved session is a locked version
    # lineage_id/lineage_name/source_system/target_system: the named lineage the session builds or edits
    "lineage_sessions": ["session_id", "version", "base_version", "pair_ids", "status", "created_at", "saved_at",
                         "saved_by", "note", "tables_approved", "lineage_id", "lineage_name", "source_system",
                         "target_system", "pair_names"],  # pair_names: JSON {pair id: the name the user gave that part of the lineage}
    "lineage_mapping_groups": [
        "session_id", "pair_id", "group_id", "source_nodes", "target_nodes", "cardinality", "transform", "method",
        "confidence", "reason", "suggested_status", "selected", "origin", "level",
    ],
    # Databricks' own lineage (UC lineage, parsed view SQL), included in every version
    "lineage_internal": [
        "map_id", "source_node", "target_node", "source_system", "source_table", "source_column",
        "tgt_system", "tgt_table", "tgt_column", "method", "confidence", "status", "reason", "group_id",
    ],
    # saved versions: append-only (APPEND_ONLY), never updated or deleted
    # version: a global id; revision: the version number inside its lineage (1, 2, ...)
    "lineage_versions": ["version", "session_id", "base_version", "pairs", "saved_at", "saved_by", "group_count",
                         "edge_count", "snapshot_path", "lineage_id", "revision", "lineage_name", "pair_names"],
    # named lineages (Source -> Databricks -> Target), one event per row: created / renamed / deleted.
    # The current state of a lineage is its last event; a deleted lineage is hidden, its saved rows stay.
    "lineage_registry": ["event_id", "lineage_id", "event", "name", "source_system", "target_system", "catalog",
                         "at", "by"],
    "lineage_saved_groups": [
        "version", "pair_id", "group_id", "source_nodes", "target_nodes", "cardinality", "transform", "method",
        "confidence", "reason", "level",
    ],
    "lineage_saved_nodes": ["version", "node_id", "node_type", "system", "name", "parent_id"],
    "lineage_saved_edges": [
        "version", "source_node", "target_node", "relationship", "level", "method", "confidence", "status", "reason",
        "group_id",
    ],
    # manual edits made in the Lineage Explorer, re-applied after every refresh:
    # kind add_link / remove_link (source_node -> target_node) or rename (node_id; value = new name, note = old name)
    "lineage_overrides": ["override_id", "kind", "node_id", "source_node", "target_node", "value", "note", "updated_at",
                          "session_id"],
    # sample-data matching (profiles hold counts, patterns and hashed sketches, never raw values)
    "lineage_sample_profile": [
        "column_node", "system", "table_name", "column_name", "row_count", "null_rate", "distinct_count",
        "min_value", "max_value", "pattern", "sketch", "sampled_at",
    ],
    "lineage_match_evidence": [
        "map_id", "value_overlap", "distinct_similarity", "pattern_match", "range_overlap", "data_score", "effect",
    ],
    # flattened, for AI/BI dashboards: every Power BI visual/field with the Oracle columns it comes from
    "lineage_end_to_end": [
        "report", "visual", "pbi_item", "source_system", "source_table", "source_column", "hops", "min_confidence",
    ],
    # graph
    "lineage_nodes": ["node_id", "node_type", "system", "name", "parent_id"],
    "lineage_edges": [
        "source_node", "target_node", "relationship", "level", "method", "confidence", "status", "reason", "group_id",
    ],
}

DOUBLE_COLUMNS = {
    "confidence", "row_count", "null_rate", "distinct_count",
    "value_overlap", "distinct_similarity", "pattern_match", "range_overlap", "data_score",
    "hops", "min_confidence", "suggested_count", "approved_count", "group_count", "edge_count",
}

# saved lineage: rows are only ever added (Delta table property delta.appendOnly = true)
APPEND_ONLY = {"lineage_versions", "lineage_saved_groups", "lineage_saved_nodes", "lineage_saved_edges",
               "lineage_registry"}
# the column that tells the rows of one append (one save, one registry event) apart
APPEND_KEY = {name: "version" for name in APPEND_ONLY} | {"lineage_registry": "event_id"}

# Databricks' own metadata is read live from <catalog>.information_schema and the lineage system tables on
# every start and refresh; it is held in memory only and never copied into tables or onto local disk
LIVE_ONLY = {"uc_columns", "uc_lineage", "uc_sql_objects"}

COLLECTED = [
    "oracle_tables", "oracle_columns", "oracle_keys", "ingestion_mapping", "uc_columns",
    "uc_lineage", "uc_sql_objects", "pbi_reports", "pbi_dataset", "pbi_tables",
    "pbi_columns", "pbi_visual_columns", "bi_tables", "bi_columns",
]

AUTO, REVIEW, ACCEPTED, REJECTED = "auto-accepted", "needs-review", "accepted", "rejected"
LIVE_STATUSES = {AUTO, ACCEPTED}


def col_type(c: str) -> str:
    return "DOUBLE" if c in DOUBLE_COLUMNS else "STRING"


def table_name(name: str, owner: str = "") -> str:
    """The table a name is stored in. Saved lineage (the append-only tables) is shared by everybody who uses the schema;
    every other table (drafts, mappings, edits, collected metadata) is the private working copy of one user (owner)."""
    return name if not owner or name in APPEND_ONLY else f"{name}__{owner}"


def ddl(catalog: str, schema: str, owner: str = "") -> list[str]:
    stmts = [f"CREATE SCHEMA IF NOT EXISTS `{catalog}`.`{schema}`"]
    for name, cols in TABLES.items():
        if name in LIVE_ONLY:
            continue
        col_sql = ", ".join(f"`{c}` {col_type(c)}" for c in cols)
        props = " TBLPROPERTIES ('delta.appendOnly' = 'true')" if name in APPEND_ONLY else ""
        stmts.append(f"CREATE TABLE IF NOT EXISTS `{catalog}`.`{schema}`.`{table_name(name, owner)}` ({col_sql}){props}")
    return stmts


# ---- node ids -------------------------------------------------------------

SOURCE = "Oracle"  # display name of the source database system of the open connection (set from Config.source_name)


def set_source(name: str) -> None:
    global SOURCE
    SOURCE = name or "Oracle"


def oracle_table(schema: str, table: str) -> str:
    return f"oracle:{schema}.{table}".upper()


def oracle_col(schema: str, table: str, col: str) -> str:
    return f"{oracle_table(schema, table)}.{col}".upper()


def uc_table(fqn: str) -> str:
    return f"uc:{fqn.lower()}"


def uc_col(fqn: str, col: str) -> str:
    return f"{uc_table(fqn)}.{col.lower()}"


def pbi_dataset(dataset_id: str) -> str:
    return f"pbi:{dataset_id}"


def pbi_table(dataset_id: str, table: str) -> str:
    return f"pbi:{dataset_id}/{table}"


def pbi_col(dataset_id: str, table: str, col: str) -> str:
    return f"{pbi_table(dataset_id, table)}.{col}"


def pbi_report(report_id: str) -> str:
    return f"pbi-report:{report_id}"


def pbi_visual(report_id: str, visual_id: str) -> str:
    return f"pbi-visual:{report_id}/{visual_id}"


def bi_container(system: str, container: str) -> str:
    return f"bi:{system}:{container}"


def bi_table(system: str, container: str, table: str) -> str:
    return f"{bi_container(system, container)}/{table}"


def bi_col(system: str, container: str, table: str, col: str) -> str:
    return f"{bi_table(system, container, table)}.{col}"


def override_id(kind: str, a: str, b: str = "") -> str:
    return hashlib.md5(f"{kind}|{a}|{b}".encode()).hexdigest()[:12]


def map_id(source_node: str, target_node: str) -> str:
    return hashlib.md5(f"{source_node}>{target_node}".encode()).hexdigest()[:12]
