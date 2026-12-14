"""Manual edits from the Lineage Explorer (add link, remove link, rename), kept in lineage_overrides.

Edits never change Oracle, Databricks or Power BI. They are stored separately and re-applied every time the
graph is built, so they survive a refresh and re-stitching:

  add_link     a column-to-column link that the stitcher missed (method "manual", status accepted)
  remove_link  hides a link the stitcher or a collector found (its status becomes rejected)
  rename       the name LineageIQ shows for a column; the node id, and so all lineage, is unchanged
"""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from . import schema as S

ADD, REMOVE, RENAME = "add_link", "remove_link", "rename"
MANUAL = "manual"


def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=S.TABLES["lineage_overrides"])


def frame(df: pd.DataFrame | None) -> pd.DataFrame:
    return _empty() if df is None or df.empty else df.reindex(columns=S.TABLES["lineage_overrides"])


def records(df: pd.DataFrame | None) -> list[dict]:
    return [{k: (None if pd.isna(v) else v) for k, v in r.items()} for r in frame(df).to_dict("records")]


def upsert(df: pd.DataFrame | None, kind: str, *, node: str = "", source: str = "", target: str = "",
           value: str = "", note: str = "", session: str = "") -> tuple[pd.DataFrame, dict]:
    df = frame(df)
    oid = S.override_id(kind, node or source, target)
    row = {"override_id": oid, "kind": kind, "node_id": node, "source_node": source, "target_node": target,
           "value": value, "note": note, "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "session_id": session}
    df = pd.concat([df[df.override_id != oid], pd.DataFrame([row])], ignore_index=True)
    return df, row


def for_session(df: pd.DataFrame | None, session: str) -> pd.DataFrame:
    """The edits that belong to one lineage session (edits are made in its preview)."""
    df = frame(df)
    return df[df.session_id.fillna("").astype(str) == session].reset_index(drop=True)


def drop(df: pd.DataFrame | None, oid: str) -> pd.DataFrame:
    df = frame(df)
    return df[df.override_id != oid].reset_index(drop=True)


def find(df: pd.DataFrame | None, kind: str, a: str, b: str = "") -> dict | None:
    df = frame(df)
    hit = df[df.override_id == S.override_id(kind, a, b)]
    return None if hit.empty else hit.iloc[0].to_dict()


def removed_pairs(df: pd.DataFrame | None) -> set[tuple[str, str]]:
    df = frame(df)
    return set(zip(df[df.kind == REMOVE].source_node, df[df.kind == REMOVE].target_node))


def apply_to_cmap(cmap: pd.DataFrame, df: pd.DataFrame | None, composed: bool = False) -> pd.DataFrame:
    """Drop rows added by earlier edits (manual_rows() adds them back), mark removed links rejected.
    composed=True: `cmap` was just built from the approved pairs, so its manual rows are IntelliMap
    mappings to keep; otherwise it is the stored map, whose manual rows all came from edits."""
    if composed:
        f = frame(df)
        added = {S.map_id(s, t) for s, t in zip(f[f.kind == ADD].source_node, f[f.kind == ADD].target_node)}
        cmap = cmap[~(cmap.map_id.isin(added) & (cmap.method == MANUAL))].copy()
    else:
        cmap = cmap[cmap.method != MANUAL].copy()
    gone = removed_pairs(df)
    if gone and not cmap.empty:
        hit = [(s, t) in gone for s, t in zip(cmap.source_node, cmap.target_node)]
        cmap.loc[hit, "status"] = S.REJECTED
        cmap.loc[hit, "reason"] = "Removed manually in the Lineage Explorer"
    return cmap.reset_index(drop=True)


def _table_and_col(nodes: dict, nid: str) -> tuple[str, str, str]:
    n = nodes.get(nid, {})
    parent = nodes.get(n.get("parent_id") or "", {})
    return n.get("system", ""), parent.get("name", ""), n.get("name", "")


def manual_rows(df: pd.DataFrame | None, nodes: pd.DataFrame) -> pd.DataFrame:
    """lineage_column_map rows for the manual links, so /api/links, exports and the dashboard include them."""
    df = frame(df)
    nd = {r["node_id"]: r for r in nodes.to_dict("records")}
    rows = []
    for r in df[df.kind == ADD].itertuples():
        if r.source_node not in nd or r.target_node not in nd:
            continue  # a column that no longer exists: keep the edit, show nothing
        ss, st, sc = _table_and_col(nd, r.source_node)
        ts, tt, tc = _table_and_col(nd, r.target_node)
        rows.append({"map_id": S.map_id(r.source_node, r.target_node), "source_node": r.source_node,
                     "target_node": r.target_node, "source_system": ss, "source_table": st, "source_column": sc,
                     "tgt_system": ts, "tgt_table": tt, "tgt_column": tc, "method": MANUAL, "confidence": 1.0,
                     "status": S.ACCEPTED, "reason": r.note if isinstance(r.note, str) and r.note else "Added manually in the Lineage Explorer"})
    return pd.DataFrame(rows, columns=S.TABLES["lineage_column_map"])


def relationship(src_system: str, tgt_system: str) -> str:
    if src_system == S.SOURCE:
        return "INGESTS_TO"
    if src_system == tgt_system and src_system not in ("Databricks",):
        return "DERIVES"  # inside a BI tool (Power BI, Tableau, ...)
    if tgt_system not in (S.SOURCE, "Databricks"):
        return "FEEDS"
    return "TRANSFORMS_TO"
