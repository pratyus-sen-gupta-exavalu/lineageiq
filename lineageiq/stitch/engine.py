"""Stitching: link Oracle, Unity Catalog and Power BI columns into lineage_column_map.

Passes, cheapest and most certain first:
  1. declared links   - Unity Catalog lineage, Power BI source_column
  2. name/type rules  - exact, case/separator, abbreviation, close spelling
  3. SQL parsing      - columns of views/jobs UC did not trace (sqlglot)
  4. LLM matching     - only inside table pairs already linked by passes 1-3
  5. sample data      - when column profiles are supplied: corroborate (+) or contradict (-) links,
                        and propose data-only links among columns still unmatched in a linked pair
"""

from __future__ import annotations

import json

import pandas as pd

from .. import schema as S
from ..llm import LLMClient, matches_of
from .names import rule_score
from .profile import compare_profiles

DATA_BOOST, DATA_PENALTY = 0.05, 0.15
DATA_ONLY_MIN, DATA_ONLY_OVERLAP, DATA_ONLY_CAP = 0.80, 0.50, 0.85
from .sqlcols import parse_select_lineage

AI_SYSTEM = (
    "You match database columns that describe the same business field across systems. "
    "Be conservative: only report a match when the columns clearly hold the same data. "
    "When a target column is computed from several source columns (e.g. amount = qty * price), list all of them. "
    'Reply with JSON only: {"matches":[{"sources":["<name>", ...],"target":"<name>",'
    '"confidence":<0..1>,"reason":"<one short sentence>"}]}'
)


class _Rows:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict] = {}

    def add(self, src, tgt, method, conf, reason, group=""):
        """src/tgt = (system, table_label, column, node_id). Rows with the same `group` are one N:1 mapping
        (several source columns computed into one target)."""
        key = (src[3], tgt[3])
        row = {
            "map_id": S.map_id(src[3], tgt[3]),
            "source_node": src[3], "target_node": tgt[3],
            "source_system": src[0], "source_table": src[1], "source_column": src[2],
            "tgt_system": tgt[0], "tgt_table": tgt[1], "tgt_column": tgt[2],
            "method": method, "confidence": round(float(conf), 2), "reason": reason, "group_id": group,
        }
        old = self.rows.get(key)
        if old is None or row["confidence"] > old["confidence"]:
            self.rows[key] = row


def _uc_cols(tables) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {}
    for r in tables["uc_columns"].itertuples():
        out.setdefault(r.table_fqn.lower(), []).append((r.column_name, r.data_type))
    return out


def _match_pair(rows: _Rows, src_cols, tgt_cols, mk_src, mk_tgt, llm, review_floor, profiles=None):
    """src_cols/tgt_cols = [(name, dtype)]; mk_* build the (system, table, col, node) tuples."""
    scored = []
    for sn, st in src_cols:
        for tn, tt in tgt_cols:
            sc = rule_score(sn, tn, st, tt)
            if sc and sc[0] >= review_floor:
                scored.append((sc[0], sc[1], sn, tn))
    scored.sort(key=lambda x: -x[0])
    used_s, used_t = set(), set()
    for score, why, sn, tn in scored:
        if sn in used_s or tn in used_t:
            continue
        used_s.add(sn)
        used_t.add(tn)
        rows.add(mk_src(sn), mk_tgt(tn), "exact" if score == 1.0 else "rule", score, why)

    if llm is not None:
        _ai_pass(rows, src_cols, tgt_cols, mk_src, mk_tgt, llm, used_s, used_t)
    if profiles:
        _data_pass(rows, src_cols, tgt_cols, mk_src, mk_tgt, profiles, used_s, used_t)


def match_columns(src_cols, tgt_cols, mk_src, mk_tgt, llm, auto: float, review: float) -> pd.DataFrame:
    """Column matches between two tables already known to be linked (rules, then the AI for what is left),
    as lineage_column_map rows with a status from the thresholds."""
    rows = _Rows()
    _match_pair(rows, src_cols, tgt_cols, mk_src, mk_tgt, llm, review)
    out = []
    for row in rows.rows.values():
        c = row["confidence"]
        status = S.AUTO if c >= auto else S.REVIEW if c >= review else None
        if status:
            out.append({**row, "status": status})
    return pd.DataFrame(out, columns=S.TABLES["lineage_column_map"])


def _ai_pass(rows, src_cols, tgt_cols, mk_src, mk_tgt, llm, used_s, used_t):
    left_s = [{"name": n, "type": t} for n, t in src_cols if n not in used_s]
    left_t = [{"name": n, "type": t} for n, t in tgt_cols if n not in used_t]
    if not left_s or not left_t:
        return
    user = (
        "Table pair already known to be linked.\n"
        f"SOURCE_COLUMNS: {json.dumps(left_s, separators=(',', ':'))}\n"
        f"TARGET_COLUMNS: {json.dumps(left_t, separators=(',', ':'))}"
    )
    try:
        resp = llm.complete_json(AI_SYSTEM, user)
    except Exception:  # a failed LLM call must not fail the run; the columns just stay unlinked
        return
    names_s, names_t = {c["name"] for c in left_s}, {c["name"] for c in left_t}
    for m in matches_of(resp):
        t = m.get("target")
        srcs = m.get("sources") or ([m["source"]] if m.get("source") else [])
        srcs = [x for x in dict.fromkeys(srcs) if x in names_s and x not in used_s]
        try:
            conf = max(0.0, min(1.0, float(m.get("confidence", 0))))
        except (TypeError, ValueError):
            continue
        if not srcs or t not in names_t or t in used_t:
            continue
        used_t.add(t)
        group = f"ai:{mk_tgt(t)[3]}" if len(srcs) > 1 else ""
        for x in srcs:
            if len(srcs) == 1:
                used_s.add(x)  # a column computed into several targets stays available
            rows.add(mk_src(x), mk_tgt(t), "ai", conf, f"{m.get('reason', '')} [{llm.name}]".strip(), group)


def _data_pass(rows, src_cols, tgt_cols, mk_src, mk_tgt, profiles, used_s, used_t):
    """Data-only links: names gave nothing, but the values clearly match. Always land in review."""
    cands = []
    for sn, _ in src_cols:
        for tn, _ in tgt_cols:
            if sn in used_s or tn in used_t:
                continue
            res = compare_profiles(profiles.get(mk_src(sn)[3]), profiles.get(mk_tgt(tn)[3]))
            if res and res[0] >= DATA_ONLY_MIN and res[1]["value_overlap"] >= DATA_ONLY_OVERLAP:
                cands.append((res[0], sn, tn, res[1]))
    for score, sn, tn, m in sorted(cands, key=lambda x: -x[0]):
        if sn in used_s or tn in used_t:
            continue
        used_s.add(sn)
        used_t.add(tn)
        rows.add(mk_src(sn), mk_tgt(tn), "data", min(DATA_ONLY_CAP, score * 0.9),
                 f"Values match: {m['value_overlap']:.0%} overlap, same pattern" if m["pattern_match"] else
                 f"Values match: {m['value_overlap']:.0%} overlap")


def _apply_evidence(rows: _Rows, profiles) -> pd.DataFrame:
    """Raise or lower confidence from sample data. Links declared by UC lineage / the model stay at 1.0."""
    ev = []
    for row in rows.rows.values():
        res = compare_profiles(profiles.get(row["source_node"]), profiles.get(row["target_node"]))
        if not res:
            continue
        score, m = res
        effect = "none"
        if row["method"] == "data":
            effect = "data-only"
        elif row["confidence"] < 1.0:
            if score >= 0.70:
                row["confidence"] = round(min(0.99, row["confidence"] + DATA_BOOST), 2)
                row["reason"] += f" | data corroborates ({m['value_overlap']:.0%} value overlap)"
                effect = "boost"
            elif score < 0.30:
                row["confidence"] = round(max(0.0, row["confidence"] - DATA_PENALTY), 2)
                row["reason"] += f" | data disagrees ({m['value_overlap']:.0%} value overlap)"
                effect = "penalty"
        ev.append({"map_id": row["map_id"], **m, "effect": effect})
    return pd.DataFrame(ev, columns=S.TABLES["lineage_match_evidence"])


def stitch(
    tables: dict[str, pd.DataFrame],
    llm: LLMClient | None = None,
    auto: float = 0.90,
    review: float = 0.60,
    prior: dict[str, str] | None = None,
    profiles: dict[str, dict] | None = None,
    return_evidence: bool = False,
):
    """Return (lineage_column_map, lineage_review_queue), plus lineage_match_evidence if asked."""
    rows = _Rows()
    uc = _uc_cols(tables)
    prior = prior or {}

    def mk_uc(fqn):
        return lambda c: ("Databricks", fqn.lower(), c, S.uc_col(fqn, c))

    # pass 1a: Unity Catalog's own column lineage
    for r in tables["uc_lineage"].itertuples():
        if pd.isna(r.source_column) or pd.isna(r.target_column):
            continue
        rows.add(mk_uc(r.source_table)(r.source_column), mk_uc(r.target_table)(r.target_column),
                 "exact", 1.0, "Unity Catalog lineage")
    uc_targets_with_lineage = {t.lower() for t in tables["uc_lineage"]["target_table"].dropna()}

    # passes 1-2 and 4: Oracle -> Bronze, per Lakeflow Connect mapping
    ora_cols: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for r in tables["oracle_columns"].itertuples():
        ora_cols.setdefault((r.schema_name.upper(), r.table_name.upper()), []).append((r.column_name, r.data_type))
    for m in tables["ingestion_mapping"].itertuples():
        if "." not in m.source_table:
            continue
        sch, tbl = m.source_table.upper().split(".", 1)
        mk_src = lambda c, sch=sch, tbl=tbl: ("Oracle", f"{sch}.{tbl}", c, S.oracle_col(sch, tbl, c))
        _match_pair(rows, ora_cols.get((sch, tbl), []), uc.get(m.target_table.lower(), []),
                    mk_src, mk_uc(m.target_table), llm, review, profiles)

    # pass 3: SQL objects UC did not trace
    names = list(uc)
    for o in tables["uc_sql_objects"].itertuples():
        target = o.target_table.lower()
        if target in uc_targets_with_lineage or target not in uc:
            continue
        tcols = {c for c, _ in uc[target]}
        parsed = parse_select_lineage(o.sql_text)
        per_target: dict[str, int] = {}
        for tc, _, _ in parsed:
            per_target[tc] = per_target.get(tc, 0) + 1
        for tc, src_tbl, sc in parsed:
            full = next((n for n in names if n == src_tbl.lower() or n.endswith("." + src_tbl.lower())), None)
            if full is None or tc not in {c.lower() for c in tcols}:
                continue
            tgt_name = next(c for c in tcols if c.lower() == tc)
            direct = per_target[tc] == 1
            rows.add(mk_uc(full)(sc), mk_uc(target)(tgt_name), "sql-parse", 0.95 if direct else 0.90,
                     "Read from SELECT list" if direct else "Used inside an expression in SQL",
                     "" if direct else f"sql:{S.uc_col(target, tgt_name)}")

    # Gold -> Power BI, per dataset table source
    pbi_cols = tables["pbi_columns"]
    pbi_cols = pbi_cols[pbi_cols["is_measure"].astype(str).str.lower() != "true"]
    for t in tables["pbi_tables"].itertuples():
        if pd.isna(t.source_table) or not t.source_table:
            continue
        src_fqn = t.source_table.lower()
        sub = pbi_cols[(pbi_cols.dataset_id == t.dataset_id) & (pbi_cols.table_name == t.table_name)]
        mk_tgt = lambda c, t=t: ("Power BI", f"{t.dataset_id}/{t.table_name}", c, S.pbi_col(t.dataset_id, t.table_name, c))
        remaining, declared_cols = [], set()
        uc_names = {c.lower(): c for c, _ in uc.get(src_fqn, [])}
        for r in sub.itertuples():
            declared = r.source_column.lower() if isinstance(r.source_column, str) else ""
            if declared in uc_names:
                declared_cols.add(uc_names[declared])
                rows.add(mk_uc(src_fqn)(uc_names[declared]), mk_tgt(r.column_name), "exact", 1.0,
                         "Declared source column in Power BI model")
            else:
                remaining.append((r.column_name, r.data_type))
        left_src = [(c, d) for c, d in uc.get(src_fqn, []) if c not in declared_cols]
        _match_pair(rows, left_src, remaining, mk_uc(src_fqn), mk_tgt, llm, review, profiles)

    evidence = _apply_evidence(rows, profiles) if profiles else pd.DataFrame(columns=S.TABLES["lineage_match_evidence"])

    # apply thresholds and earlier human decisions
    out = []
    for row in rows.rows.values():
        c = row["confidence"]
        status = S.AUTO if c >= auto else S.REVIEW if c >= review else None
        if row["map_id"] in prior and prior[row["map_id"]] in (S.ACCEPTED, S.REJECTED):
            status = prior[row["map_id"]]
        if status:
            out.append({**row, "status": status})
    cmap = pd.DataFrame(out, columns=S.TABLES["lineage_column_map"])
    q = cmap[cmap.status == S.REVIEW].copy()
    queue = pd.DataFrame({
        "map_id": q.map_id, "source_node": q.source_node, "target_node": q.target_node,
        "confidence": q.confidence, "reason": q.reason, "decision": "",
    }, columns=S.TABLES["lineage_review_queue"])
    cmap, queue = cmap.reset_index(drop=True), queue.reset_index(drop=True)
    if return_evidence:
        return cmap, queue, evidence[evidence.map_id.isin(cmap.map_id)].reset_index(drop=True)
    return cmap, queue
