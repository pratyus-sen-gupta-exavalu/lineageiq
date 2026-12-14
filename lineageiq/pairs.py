"""Pairs of systems (ui_config.json "pairs", e.g. Oracle -> Databricks, then Databricks -> Power BI).

Helpers used by the session flow (sessions.py): which collected tables belong to which system (gate() hides the
systems a version does not include) and the linked table pairs the IntelliMap lists (table_pairs()).
The rest of this module is the earlier pair flow (lineage_pairs, lineage_pair_mappings); its stored drafts are
read once by pipeline.migrate() and are otherwise no longer used.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from . import schema as S

INTERNAL = "databricks-internal"
HUB = "Databricks"
def source_pairs(pairs: list[dict]) -> list[dict]:
    """The configured pairs with the source database named as the open connection names it (default: Oracle)."""
    return [{**p, "source": S.SOURCE if p["source"] == "Oracle" else p["source"], "target": S.SOURCE if p["target"] == "Oracle" else p["target"],
             "label": p["label"].replace("Oracle", S.SOURCE)} for p in pairs]


def system_tables() -> dict[str, list[str]]:
    """Collected tables that belong to each non-UC system. The source database, whatever its engine, is kept in the oracle_* tables."""
    return {S.SOURCE: ["oracle_tables", "oracle_columns", "oracle_keys"],
            "Power BI": ["pbi_reports", "pbi_dataset", "pbi_tables", "pbi_columns", "pbi_visual_columns"]}
BI_TABLES = ["bi_tables", "bi_columns"]  # shared by Tableau and other tools, one row set per system
DRAFT, APPROVED = "draft", "approved"


def is_bi(system: str) -> bool:
    """Systems kept in bi_tables / bi_columns: Tableau and the configured other tool."""
    return system not in system_tables() and system != HUB


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _b(v) -> bool:
    return str(v).lower() == "true"


def _s(v) -> str:
    return "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v)


def in_use(pairs: pd.DataFrame | None) -> bool:
    """True once the pair flow has started (otherwise the older one-shot stitching result is used)."""
    return pairs is not None and not pairs.empty


def approved_systems(pairs: pd.DataFrame) -> set[str]:
    ok = pairs[pairs.status == APPROVED]
    return {HUB} | set(ok.source_system) | set(ok.target_system)


def gate(tables: dict[str, pd.DataFrame], keep: set[str]) -> dict[str, pd.DataFrame]:
    """A copy of `tables` with the systems not in `keep` emptied, so they are neither stitched nor drawn."""
    out = dict(tables)
    for system, names in system_tables().items():
        if system in keep:
            continue
        for n in names:
            out[n] = pd.DataFrame(columns=S.TABLES[n])
        if "ingestion_mapping" in out:
            im = out["ingestion_mapping"]
            out["ingestion_mapping"] = im[im.source_system.astype(str).str.lower() != system.lower()].reset_index(drop=True)
    for n in BI_TABLES:
        if n in out and out[n] is not None and len(out[n]):
            out[n] = out[n][out[n].system.isin(keep)].reset_index(drop=True)
    return out


# ---- what the IntelliMap shows: linked table pairs and their columns --------------------------------
def table_pairs(pair: dict, tables: dict[str, pd.DataFrame]) -> list[dict]:
    """[{id, source: {id, name, cols}, target: {id, name, cols}}] for the two systems of `pair`."""
    uc: dict[str, list[dict]] = {}
    for r in tables["uc_columns"].sort_values("ordinal", key=lambda s: pd.to_numeric(s, errors="coerce")).itertuples():
        uc.setdefault(r.table_fqn.lower(), []).append({"id": S.uc_col(r.table_fqn, r.column_name), "name": r.column_name.lower(), "dtype": _s(r.data_type)})
    groups = []
    if (pair["source"], pair["target"]) == (S.SOURCE, HUB):
        ora: dict[tuple, list[dict]] = {}
        for r in tables["oracle_columns"].itertuples():
            ora.setdefault((r.schema_name.upper(), r.table_name.upper()), []).append(
                {"id": S.oracle_col(r.schema_name, r.table_name, r.column_name), "name": r.column_name, "dtype": _s(r.data_type)})
        for m in tables["ingestion_mapping"].itertuples():
            if str(m.source_system).lower() != S.SOURCE.lower() or "." not in str(m.source_table):
                continue
            sch, tbl = m.source_table.upper().split(".", 1)
            # a mapping-file row is only offered when both tables were actually read (else it can't be mapped or saved)
            if (sch, tbl) not in ora or m.target_table.lower() not in uc:
                continue
            groups.append({"id": f"{sch}.{tbl}>{m.target_table.lower()}", "via": _s(m.pipeline_name),
                           "source": {"id": S.oracle_table(sch, tbl), "name": f"{sch}.{tbl}", "cols": ora.get((sch, tbl), [])},
                           "target": {"id": S.uc_table(m.target_table), "name": m.target_table.lower(), "cols": uc.get(m.target_table.lower(), [])}})
    elif (pair["source"], pair["target"]) == (HUB, "Power BI"):
        ds_name = dict(zip(tables["pbi_dataset"].dataset_id, tables["pbi_dataset"].dataset_name))
        cols = tables["pbi_columns"]
        cols = cols[cols.is_measure.astype(str).str.lower() != "true"]
        for t in tables["pbi_tables"].itertuples():
            if not isinstance(t.source_table, str) or not t.source_table:
                continue
            sub = cols[(cols.dataset_id == t.dataset_id) & (cols.table_name == t.table_name)]
            groups.append({"id": f"{t.source_table.lower()}>{t.dataset_id}/{t.table_name}", "via": "Power BI import",
                           "source": {"id": S.uc_table(t.source_table), "name": t.source_table.lower(), "cols": uc.get(t.source_table.lower(), [])},
                           "target": {"id": S.pbi_table(t.dataset_id, t.table_name), "name": f"{ds_name.get(t.dataset_id, t.dataset_id)} / {t.table_name}",
                                      "cols": [{"id": S.pbi_col(t.dataset_id, t.table_name, c.column_name), "name": c.column_name,
                                                "dtype": _s(c.data_type)} for c in sub.itertuples()]}})
    elif pair["source"] == HUB and is_bi(pair["target"]) and "bi_tables" in tables:
        system = pair["target"]
        bc = tables["bi_columns"]
        bc = bc[bc.system == system]
        for t in tables["bi_tables"][tables["bi_tables"].system == system].itertuples():
            if not isinstance(t.source_table, str) or not t.source_table or t.source_table.lower() not in uc:
                continue
            sub = bc[(bc.container == t.container) & (bc.table_name == t.table_name)]
            groups.append({"id": f"{t.source_table.lower()}>{t.container}/{t.table_name}", "via": f"{system} data source",
                           "source": {"id": S.uc_table(t.source_table), "name": t.source_table.lower(), "cols": uc.get(t.source_table.lower(), [])},
                           "target": {"id": S.bi_table(system, t.container, t.table_name), "name": f"{t.container} / {t.table_name}",
                                      "cols": [{"id": S.bi_col(system, t.container, t.table_name, c.column_name), "name": c.column_name,
                                                "dtype": _s(c.data_type)} for c in sub.itertuples()]}})
    return groups


# ---- suggestions and the stored working set ----------------------------------------------------------
def mapping_rows(pair_id: str, cmap: pd.DataFrame, selected_fn) -> pd.DataFrame:
    rows = []
    for r in cmap.itertuples():
        sel = selected_fn(r)
        rows.append({"pair_id": pair_id, "map_id": r.map_id, "source_node": r.source_node, "target_node": r.target_node,
                     "source_system": r.source_system, "source_table": r.source_table, "source_column": r.source_column,
                     "tgt_system": r.tgt_system, "tgt_table": r.tgt_table, "tgt_column": r.tgt_column, "method": r.method,
                     "confidence": float(r.confidence), "reason": r.reason, "suggested_status": r.status,
                     "selected": str(sel).lower(), "approved": "false", "origin": "suggested"})
    return pd.DataFrame(rows, columns=S.TABLES["lineage_pair_mappings"])


def merge(previous: pd.DataFrame, fresh: pd.DataFrame) -> pd.DataFrame:
    """New suggestions on top of earlier decisions: a mapping seen before keeps its tick and approval;
    mappings the user added stay; suggestions that disappeared but were approved stay approved."""
    prev = {r["map_id"]: r for r in previous.to_dict("records")}
    out = []
    for r in fresh.to_dict("records"):
        p = prev.pop(r["map_id"], None)
        if p is not None:
            r["selected"], r["approved"] = p["selected"], p["approved"]
        out.append(r)
    out += [p for p in prev.values() if p["origin"] == "user" or _b(p["approved"])]
    return pd.DataFrame(out, columns=S.TABLES["lineage_pair_mappings"])


def compose_cmap(mappings: pd.DataFrame, pairs: pd.DataFrame) -> pd.DataFrame:
    """lineage_column_map = the approved mappings of every approved pair (plus the internal pair)."""
    ok = set(pairs[pairs.status == APPROVED].pair_id)
    m = mappings[mappings.pair_id.isin(ok) & (mappings.approved.astype(str).str.lower() == "true")]
    rows = []
    for r in m.itertuples():
        status = r.suggested_status if r.pair_id == INTERNAL and r.suggested_status in S.LIVE_STATUSES else S.ACCEPTED
        rows.append({"map_id": r.map_id, "source_node": r.source_node, "target_node": r.target_node,
                     "source_system": r.source_system, "source_table": r.source_table, "source_column": r.source_column,
                     "tgt_system": r.tgt_system, "tgt_table": r.tgt_table, "tgt_column": r.tgt_column, "method": r.method,
                     "confidence": float(r.confidence), "status": status, "reason": r.reason})
    return pd.DataFrame(rows, columns=S.TABLES["lineage_column_map"]).drop_duplicates("map_id").reset_index(drop=True)


def upsert_pair(pairs: pd.DataFrame, pair_id: str, source: str, target: str, **fields) -> pd.DataFrame:
    pairs = pairs.reindex(columns=S.TABLES["lineage_pairs"])
    old = pairs[pairs.pair_id == pair_id]
    row = old.iloc[0].to_dict() if len(old) else {"pair_id": pair_id, "source_system": source, "target_system": target,
                                                    "status": DRAFT, "generated_at": None, "approved_at": None,
                                                    "suggested_count": 0.0, "approved_count": 0.0, "note": ""}
    row.update(fields)
    rest = pairs[pairs.pair_id != pair_id]
    return pd.concat([rest, pd.DataFrame([row])], ignore_index=True) if len(rest) else pd.DataFrame([row], columns=S.TABLES["lineage_pairs"])


def internal_rows(cmap: pd.DataFrame) -> pd.DataFrame:
    """The Databricks-internal part of a stitch result, approved as it stands."""
    inner = cmap[(cmap.source_system == HUB) & (cmap.tgt_system == HUB) & cmap.status.isin(S.LIVE_STATUSES)]
    rows = mapping_rows(INTERNAL, inner, lambda r: True)
    rows["approved"] = "true"
    return rows


def set_internal(pairs: pd.DataFrame, mappings: pd.DataFrame, cmap: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    rows = internal_rows(cmap)
    keep = mappings[mappings.pair_id != INTERNAL]
    mappings = pd.concat([keep, rows], ignore_index=True) if len(keep) else rows
    pairs = upsert_pair(pairs, INTERNAL, HUB, HUB, status=APPROVED, generated_at=now(), approved_at=now(),
                        suggested_count=float(len(rows)), approved_count=float(len(rows)))
    return pairs, mappings


def bootstrap(pairs_cfg: list[dict], cmap: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """First start after the switch to the pair flow: keep the earlier stitching result as drafts to review
    (nothing is regenerated, so no LLM calls), and the Databricks-internal lineage as approved."""
    pairs = pd.DataFrame(columns=S.TABLES["lineage_pairs"])
    mappings = pd.DataFrame(columns=S.TABLES["lineage_pair_mappings"])
    pairs, mappings = set_internal(pairs, mappings, cmap)
    for p in pairs_cfg:
        sub = cmap[(cmap.source_system == p["source"]) & (cmap.tgt_system == p["target"])]
        if sub.empty:
            continue
        rows = mapping_rows(p["id"], sub, lambda r: r.status in S.LIVE_STATUSES)
        mappings = pd.concat([mappings, rows], ignore_index=True)
        pairs = upsert_pair(pairs, p["id"], p["source"], p["target"], status=DRAFT, generated_at=now(),
                            suggested_count=float(len(rows)), note="From the earlier stitching run")
    return pairs, mappings
