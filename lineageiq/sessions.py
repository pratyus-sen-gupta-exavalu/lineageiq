"""Lineage sessions: map -> preview -> save, each save a locked, versioned lineage.

A *session* builds one version of the lineage. It starts from the latest saved version (its base: every
mapping group of the base is copied in, ticked) and adds one pair of systems, e.g. Oracle -> Databricks for
v1, then Databricks -> Power BI for v2. Steps:

  draft    the IntelliMap: mapping groups are suggested, ticked, edited, merged or split
  preview  the lineage built from the ticked groups is shown in the Lineage Explorer, where links and
           names can still be edited (lineage_overrides rows of this session)
  saved    the version is written to the append-only tables (lineage_versions, lineage_saved_*) and a JSON
           snapshot to a Unity Catalog volume; it can never be edited again. A change is a new version.

Mapping is done in two levels per pair. First the *table mapping* (level "table"): source tables -> target
tables, 1:1, 1:N, N:1 or N:M; once it is approved (lineage_sessions.tables_approved) the *column mapping* opens,
one block per ticked table mapping. A *mapping group* is one IntelliMap row: source columns -> target columns
(1:1, 1:N, N:1 or N:M). In the graph it is one edge per source x target, all carrying the group's id; table
groups are kept with the version but are not drawn (the graph's table level comes from the columns). Groups of a pair that is not in any session
yet are kept aside ("parked", session_id "") until a session adds that pair.

Lineage inside Databricks (Unity Catalog lineage, parsed view SQL) is the system's own: it is kept in
lineage_internal, refreshed with the metadata, and included in every version.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

import pandas as pd

from . import schema as S
from .lineage_view import cardinality
from .pairs import HUB, gate, table_pairs  # noqa: F401  (re-exported for callers)

DRAFT, PREVIEW, SAVED = "draft", "preview", "saved"
OPEN = (DRAFT, PREVIEW)
PARKED = ""
SUGGESTED, USER, BASE = "suggested", "user", "base"
TABLE, COLUMN = "table", "column"


class Locked(Exception):
    """An edit to a saved version, or to a session that is not at the step the edit belongs to."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _s(v) -> str:
    return "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v)


def _b(v) -> bool:
    return str(v).lower() == "true"


def pair_names(row) -> dict:
    """{pair id: custom name} of a session or version row (empty when none were given)."""
    try:
        d = json.loads(_s(row.get("pair_names")) or "{}")
    except ValueError:
        return {}
    return {k: v for k, v in d.items() if isinstance(v, str) and v.strip()} if isinstance(d, dict) else {}


def jl(items) -> str:
    return json.dumps(list(items), separators=(",", ":"))


def pl(text) -> list:
    try:
        v = json.loads(_s(text) or "[]")
        return v if isinstance(v, list) else []
    except ValueError:
        return []


def group_id(sources, targets) -> str:
    key = "|".join(sorted(sources)) + ">" + "|".join(sorted(targets))
    return "g" + hashlib.md5(key.encode()).hexdigest()[:11]


def frame(df: pd.DataFrame | None, name: str) -> pd.DataFrame:
    return pd.DataFrame(columns=S.TABLES[name]) if df is None or df.empty else df.reindex(columns=S.TABLES[name])


def concat(*dfs: pd.DataFrame) -> pd.DataFrame:
    keep = [d for d in dfs if d is not None and len(d)]
    if not keep:
        return dfs[0].iloc[0:0] if dfs else pd.DataFrame()
    return pd.concat(keep, ignore_index=True) if len(keep) > 1 else keep[0].reset_index(drop=True)


# ---- sessions and versions -------------------------------------------------------------------------
def open_session(sessions: pd.DataFrame) -> dict | None:
    sessions = frame(sessions, "lineage_sessions")
    o = sessions[sessions.status.isin(OPEN)]
    return None if o.empty else o.iloc[-1].to_dict()


def session_row(sessions: pd.DataFrame, sid: str) -> dict:
    sessions = frame(sessions, "lineage_sessions")
    hit = sessions[sessions.session_id == sid]
    if hit.empty:
        raise KeyError(sid)
    return hit.iloc[0].to_dict()


def latest_version(versions: pd.DataFrame) -> int:
    versions = frame(versions, "lineage_versions")
    v = pd.to_numeric(versions.version, errors="coerce").dropna()
    return int(v.max()) if len(v) else 0


def version_row(versions: pd.DataFrame, v: int) -> dict:
    versions = frame(versions, "lineage_versions")
    hit = versions[versions.version.astype(str) == str(v)]
    if hit.empty:
        raise KeyError(f"version {v}")
    return hit.iloc[0].to_dict()


def update_session(sessions: pd.DataFrame, sid: str, **fields) -> pd.DataFrame:
    sessions = frame(sessions, "lineage_sessions").copy()
    hit = sessions.session_id == sid
    for k, v in fields.items():
        sessions.loc[hit, k] = v
    return sessions


def systems_of(pairs_cfg: list[dict], pair_ids) -> set[str]:
    out = {HUB}
    for p in pairs_cfg:
        if p["id"] in set(pair_ids):
            out |= {p["source"], p["target"]}
    return out


def pair_of(pairs_cfg: list[dict], pid: str) -> dict:
    p = next((p for p in pairs_cfg if p["id"] == pid), None)
    if p is None:
        raise KeyError(pid)
    return p


# ---- named lineages ---------------------------------------------------------------------------------
# A lineage is the whole path Source -> Databricks -> Target, with a name the user gives. Its versions are
# rows of lineage_versions with its lineage_id (revision 1, 2, ...); versions saved before lineages had names
# (no lineage_id) belong to one lineage, LEGACY.
LEGACY = "lin-legacy"
CREATED, RENAMED, DELETED, EXTENDED = "created", "renamed", "deleted", "extended"


def lineage_of(value) -> str:
    return _s(value) or LEGACY


def new_lineage_id(name: str) -> str:
    slug = "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-")[:30] or "lineage"
    return f"lin-{slug}-{hashlib.md5((name + now()).encode()).hexdigest()[:6]}"


def ends(pairs_cfg: list[dict], pair_ids) -> tuple[str, str]:
    """(source, target) of a lineage from its pairs: the system feeding Databricks and the one Databricks feeds."""
    ps = [p for p in pairs_cfg if p["id"] in set(pair_ids)]
    src = next((p["source"] for p in ps if p["target"] == HUB), "")
    tgt = next((p["target"] for p in ps if p["source"] == HUB), "")
    return src, tgt


def end_of(name: str) -> str:
    """A lineage end: Databricks (the hub itself) and nothing are both 'no outside system on this side'."""
    return "" if _s(name).strip() in ("", HUB) else _s(name).strip()


def pairs_for(pairs_cfg: list[dict], source: str, target: str) -> list[str]:
    """The pairs of a lineage: Source -> Databricks, Databricks -> Target, or both. Databricks is always one end;
    a lineage covers one direction first and can be extended with the other later."""
    if _s(source).strip() == HUB and _s(target).strip() == HUB:  # asked for explicitly: Unity Catalog tables feeding Unity Catalog tables
        pid = next((p["id"] for p in pairs_cfg if p["source"] == HUB and p["target"] == HUB), None)
        if pid is None:
            raise ValueError("Databricks-to-Databricks lineage is not configured (ui_config.json pairs).")
        return [pid]
    source, target = end_of(source), end_of(target)
    if not source and not target:
        raise ValueError("Pick a source or a target system, or Databricks on both sides.")
    out = []
    if source:
        a = next((p["id"] for p in pairs_cfg if p["source"] == source and p["target"] == HUB), None)
        if a is None:
            raise ValueError(f"{source} cannot be a source system")
        out.append(a)
    if target:
        b = next((p["id"] for p in pairs_cfg if p["source"] == HUB and p["target"] == target), None)
        if b is None:
            raise ValueError(f"{target} cannot be a target system")
        out.append(b)
    return out


def default_name(source: str, target: str) -> str:
    """'Oracle → Power BI'; a missing end (a draft from before named lineages) is Databricks."""
    return f"{source or HUB} → {target or HUB}"


def lineage_versions(versions: pd.DataFrame, lid: str) -> pd.DataFrame:
    """The versions of one lineage, oldest first, with their revision numbers filled in."""
    v = frame(versions, "lineage_versions").copy()
    v = v[v.lineage_id.map(lineage_of) == lid].copy()
    v["_n"] = pd.to_numeric(v.version, errors="coerce")
    v = v.sort_values("_n")
    rank = range(1, len(v) + 1)
    v["revision"] = [_s(r) or str(i) for r, i in zip(v.revision, rank)]
    return v.drop(columns=["_n"]).reset_index(drop=True)


def lineage_latest(versions: pd.DataFrame, lid: str) -> int:
    v = lineage_versions(versions, lid)
    return int(float(v.version.iloc[-1])) if len(v) else 0


def lineages(registry: pd.DataFrame, versions: pd.DataFrame, pairs_cfg: list[dict]) -> dict[str, dict]:
    """Every lineage's current state: name, systems, deleted or not. The last registry event wins."""
    out: dict[str, dict] = {}
    v = frame(versions, "lineage_versions")
    legacy = v[v.lineage_id.map(lineage_of) == LEGACY]
    if len(legacy):
        lv = lineage_versions(v, LEGACY)
        src, tgt = ends(pairs_cfg, pl(lv.pairs.iloc[-1]))
        out[LEGACY] = {"lineage_id": LEGACY, "name": default_name(src or "Databricks", tgt or "Databricks"),
                       "source": src, "target": tgt, "created_at": _s(lv.saved_at.iloc[0]), "deleted": False}
    reg = frame(registry, "lineage_registry")
    for r in reg.sort_values("at", kind="stable").to_dict("records"):
        st = out.setdefault(r["lineage_id"], {"lineage_id": r["lineage_id"], "name": "", "source": "", "target": "",
                                              "created_at": _s(r["at"]), "deleted": False})
        if r["event"] == CREATED:
            st.update(name=_s(r["name"]), source=_s(r["source_system"]), target=_s(r["target_system"]), created_at=_s(r["at"]))
        elif r["event"] == RENAMED:
            st["name"] = _s(r["name"]) or st["name"]
        elif r["event"] == EXTENDED:  # the other direction was added: the lineage now reaches the new end too
            st["name"] = _s(r["name"]) or st["name"]
            st["source"], st["target"] = _s(r["source_system"]) or st["source"], _s(r["target_system"]) or st["target"]
        elif r["event"] == DELETED:
            st["deleted"] = True
    return out


def registry_row(lid: str, event: str, name: str = "", source: str = "", target: str = "", catalog: str = "",
                 by: str = "") -> dict:
    at = now()
    return {"event_id": f"e{hashlib.md5((lid + event + at + name).encode()).hexdigest()[:12]}", "lineage_id": lid,
            "event": event, "name": name, "source_system": source, "target_system": target, "catalog": catalog,
            "at": at, "by": by}


# ---- mapping groups ---------------------------------------------------------------------------------
def is_table(groups: pd.DataFrame) -> pd.Series:
    """Rows that are table mappings (rows from before the table level have no level: column mappings)."""
    return groups.reindex(columns=["level"])["level"].fillna("").astype(str) == TABLE


def columns_only(groups: pd.DataFrame) -> pd.DataFrame:
    return groups[~is_table(groups)]


def tables_only(groups: pd.DataFrame) -> pd.DataFrame:
    return groups[is_table(groups)]


def tables_approved(sess: dict) -> list[str]:
    return pl(sess.get("tables_approved"))


def group_record(session_id: str, pair_id: str, sources, targets, *, transform="", method="manual",
                 confidence=1.0, reason="", suggested_status="", selected=False, origin=USER, gid="",
                 level=COLUMN) -> dict:
    sources, targets = list(dict.fromkeys(sources)), list(dict.fromkeys(targets))
    return {"session_id": session_id, "pair_id": pair_id, "group_id": gid or group_id(sources, targets),
            "source_nodes": jl(sources), "target_nodes": jl(targets),
            "cardinality": cardinality(len(sources), len(targets)), "transform": transform, "method": method,
            "confidence": float(confidence), "reason": reason, "suggested_status": suggested_status,
            "selected": str(bool(selected)).lower(), "origin": origin, "level": level}


def suggestion_groups(session_id: str, pair_id: str, cross: pd.DataFrame) -> pd.DataFrame:
    """Stitch rows between the two systems of a pair -> mapping groups. Rows the engine tagged with the same
    group (several columns computed into one) become one N:1 group; every other row is a 1:1 group.
    Ticked: 1:1 suggestions at or above the auto threshold. N:1 suggestions always wait for a person."""
    rows = []
    cross = cross.copy()
    if "group_id" not in cross:
        cross["group_id"] = ""
    cross["group_id"] = cross["group_id"].fillna("").astype(str)
    single = cross[cross.group_id == ""]
    for r in single.itertuples():
        rows.append(group_record(session_id, pair_id, [r.source_node], [r.target_node], method=r.method,
                                 confidence=float(r.confidence), reason=_s(r.reason), suggested_status=r.status,
                                 selected=r.status == S.AUTO, origin=SUGGESTED))
    for _, g in cross[cross.group_id != ""].groupby("group_id", sort=False):
        status = S.REVIEW if (g.status == S.REVIEW).any() or len(g) > 1 else S.AUTO
        rows.append(group_record(session_id, pair_id, list(g.source_node), list(dict.fromkeys(g.target_node)),
                                 method=g.method.iloc[0], confidence=float(g.confidence.min()),
                                 reason="; ".join(dict.fromkeys(_s(x) for x in g.reason if _s(x))),
                                 suggested_status=status, selected=len(g) == 1 and status == S.AUTO, origin=SUGGESTED))
    return pd.DataFrame(rows, columns=S.TABLES["lineage_mapping_groups"]).drop_duplicates("group_id")


def merge(previous: pd.DataFrame, fresh: pd.DataFrame) -> pd.DataFrame:
    """New suggestions on top of earlier decisions: a group seen before keeps its tick, note and decision;
    groups the user made or that came from the base version stay; vanished suggestions stay only if ticked."""
    prev = {r["group_id"]: r for r in previous.to_dict("records")}
    out = []
    for r in fresh.to_dict("records"):
        p = prev.pop(r["group_id"], None)
        if p is not None:
            r.update(selected=p["selected"], transform=p["transform"], origin=p["origin"])
            if p["suggested_status"] in (S.ACCEPTED, S.REJECTED):
                r["suggested_status"] = p["suggested_status"]
        out.append(r)
    out += [p for p in prev.values() if p["origin"] != SUGGESTED or _b(p["selected"])]
    return pd.DataFrame(out, columns=S.TABLES["lineage_mapping_groups"])


def expand(groups: pd.DataFrame, info: dict) -> pd.DataFrame:
    """The ticked groups as lineage_column_map rows: one per source x target, each carrying its group id.
    Columns that no longer exist are skipped (see drift())."""
    rows = []
    groups = columns_only(groups)
    sel = groups[groups.selected.astype(str).str.lower() == "true"]
    size = [len(pl(a)) * len(pl(b)) for a, b in zip(sel.source_nodes, sel.target_nodes)]
    sel = sel.assign(_n=size).sort_values("_n", ascending=False, kind="stable")  # an edge shared by two groups belongs to the larger one
    for g in sel.itertuples():
        note = _s(g.transform)
        reason = _s(g.reason) or "Mapped in IntelliMap"
        if note:
            reason = f"{reason} | transform: {note}"
        for s in pl(g.source_nodes):
            for t in pl(g.target_nodes):
                if s not in info or t not in info:
                    continue
                rows.append({"map_id": S.map_id(s, t), "source_node": s, "target_node": t,
                             "source_system": info[s][0], "source_table": info[s][1], "source_column": info[s][2],
                             "tgt_system": info[t][0], "tgt_table": info[t][1], "tgt_column": info[t][2],
                             "method": _s(g.method) or "manual", "confidence": float(g.confidence or 1.0),
                             "status": S.ACCEPTED, "reason": reason, "group_id": g.group_id})
    return pd.DataFrame(rows, columns=S.TABLES["lineage_column_map"]).drop_duplicates("map_id").reset_index(drop=True)


def internal_rows(cmap: pd.DataFrame) -> pd.DataFrame:
    """The Databricks-internal part of a stitch result: the system's own lineage, kept as it stands."""
    inner = cmap[(cmap.source_system == HUB) & (cmap.tgt_system == HUB) & cmap.status.isin(S.LIVE_STATUSES)]
    return inner.reindex(columns=S.TABLES["lineage_internal"]).reset_index(drop=True)


def drift(groups: pd.DataFrame, info: dict) -> list[str]:
    """Columns used by saved mapping groups that the last metadata refresh no longer found."""
    gone = []
    for g in columns_only(groups).itertuples():
        gone += [n for n in pl(g.source_nodes) + pl(g.target_nodes) if n not in info]
    return sorted(set(gone))


def saved_groups_rows(version: int, groups: pd.DataFrame) -> pd.DataFrame:
    g = groups[groups.selected.astype(str).str.lower() == "true"].copy()
    g["version"] = str(version)
    return g.reindex(columns=S.TABLES["lineage_saved_groups"]).reset_index(drop=True)


def base_groups(saved_groups: pd.DataFrame, version: int, session_id: str) -> pd.DataFrame:
    """The groups of a saved version, copied into a new session (ticked, origin "base")."""
    sg = frame(saved_groups, "lineage_saved_groups")
    sg = sg[sg.version.astype(str) == str(version)]
    out = sg.drop(columns=["version"]).copy()
    out["session_id"], out["suggested_status"], out["selected"], out["origin"] = session_id, S.ACCEPTED, "true", BASE
    return out.reindex(columns=S.TABLES["lineage_mapping_groups"]).reset_index(drop=True)


# ---- table level -------------------------------------------------------------------------------------
def col_tables(tinfo: dict) -> dict[str, str]:
    """column node id -> table node id, from table_info()."""
    return {c["id"]: tid for tid, (_sys, _name, cols) in tinfo.items() for c in cols}


def _norm(s: str) -> str:
    return "".join(ch for ch in s.lower() if ch.isalnum())


def _stem(s: str) -> str:
    return s[:-1] if len(s) > 3 and s.endswith("s") else s


def _table_affinity(a: tuple, b: tuple) -> tuple[float, str]:
    """How likely two tables (system, label, columns) are the same data: one name contained in the other
    (customers / raw_customers) and the share of column names they have in common. (0, "") when unrelated."""
    na, nb = _stem(_norm(_base_name(a[1]))), _stem(_norm(_base_name(b[1])))
    name = 0.0
    if na and nb and len(min(na, nb, key=len)) >= 3 and (na in nb or nb in na):
        name = 0.7
    ca, cb = {_norm(c["name"]) for c in a[2]}, {_norm(c["name"]) for c in b[2]}
    common = len(ca & cb)
    share = common / min(len(ca), len(cb)) if ca and cb else 0.0
    if name and share >= 0.5:
        return round(min(0.9, 0.7 + share * 0.2), 2), f"Similar table name and {common} shared column name(s)"
    if name:
        return 0.65, "Similar table name"
    if common >= 3 and share >= 0.6:
        return round(0.5 + share * 0.2, 2), f"{common} column names in common"
    return 0.0, ""


def _base_name(name: str) -> str:
    return name.rsplit("/", 1)[-1].rsplit(".", 1)[-1].lower()


def short_label(label: str) -> str:
    """The table name only: 'workspace.sales_demo.raw_orders' -> 'raw_orders', 'SalesDemo / Sales' -> 'Sales'."""
    return label.rsplit("/", 1)[-1].rsplit(".", 1)[-1].strip()


def display_names(labels: dict[str, str]) -> dict[str, str]:
    """Table names only; where two tables share a name, their schema (or container) is added to tell them apart."""
    counts: dict[str, int] = {}
    for lab in labels.values():
        counts[short_label(lab).lower()] = counts.get(short_label(lab).lower(), 0) + 1
    out = {}
    for tid, lab in labels.items():
        sh = short_label(lab)
        if counts[sh.lower()] > 1:
            parts = [p.strip() for p in lab.replace(" / ", "/").replace("/", ".").split(".")]
            sh = ".".join(parts[-2:]) if len(parts) > 1 else sh
        out[tid] = sh
    return out


def table_suggestions(session_id: str, pair: dict, declared: list[dict], cross: pd.DataFrame, tinfo: dict,
                      auto: float = 0.9) -> pd.DataFrame:
    """Suggested table mappings for a pair: the declared links (ingestion pipelines, BI sources; ticked), table
    pairs the column suggestions point at, and tables with the same name (both waiting for a person)."""
    rows: dict[str, dict] = {}

    def add(srcs, tgts, **kw):
        rec = group_record(session_id, pair["id"], srcs, tgts, origin=SUGGESTED, level=TABLE, **kw)
        rows.setdefault(rec["group_id"], rec)

    covered: set[tuple[str, str]] = set()
    for tp in declared:
        s, t = tp["source"]["id"], tp["target"]["id"]
        covered.add((s, t))
        add([s], [t], method="declared", confidence=1.0, suggested_status=S.AUTO, selected=True,
            reason=f"Declared link{' via ' + tp['via'] if tp.get('via') else ''}")
    c2t = col_tables(tinfo)
    if len(cross):
        hits: dict[tuple[str, str], list] = {}
        for r in cross.itertuples():
            st, tt = c2t.get(r.source_node), c2t.get(r.target_node)
            if st and tt and (st, tt) not in covered:
                hits.setdefault((st, tt), []).append(float(r.confidence or 0))
        for (st, tt), confs in hits.items():
            covered.add((st, tt))
            conf = round(min(0.95, max(confs)), 2)
            add([st], [tt], method="rule", confidence=conf, suggested_status=S.REVIEW, selected=False,
                reason=f"{len(confs)} column match(es) between these tables")
    srcs = [tid for tid, v in tinfo.items() if v[0] == pair["source"]]
    tgts = [tid for tid, v in tinfo.items() if v[0] == pair["target"]]
    by_name: dict[str, list[str]] = {}
    for t in tgts:
        by_name.setdefault(_base_name(tinfo[t][1]), []).append(t)
    linked = {s for s, _ in covered}
    for s in srcs:
        if s in linked:
            continue
        for t in by_name.get(_base_name(tinfo[s][1]), []):
            if t == s:  # Databricks to Databricks: a table is not its own source
                continue
            add([s], [t], method="exact", confidence=0.8, suggested_status=S.REVIEW, selected=False,
                reason="Same table name")
    # tables nothing declares or names alike: judge by what they hold (similar names, shared column names)
    done_src = {pl(r["source_nodes"])[0] for r in rows.values() if pl(r["source_nodes"])}
    for s in ([] if declared else srcs):  # only when the pair declares no links itself (an ingestion mapping, a BI source)
        if s in done_src:
            continue
        found = []
        for t in tgts:
            score, why = _table_affinity(tinfo[s], tinfo[t])
            if score and t != s:
                found.append((score, t, why))
        for score, t, why in sorted(found, key=lambda x: -x[0])[:3]:
            add([s], [t], method="rule", confidence=score, suggested_status=S.REVIEW, selected=False, reason=why)
    return pd.DataFrame(list(rows.values()), columns=S.TABLES["lineage_mapping_groups"])


def derive_table_groups(session_id: str, pair_id: str, col_groups: pd.DataFrame, c2t: dict, origin: str) -> pd.DataFrame:
    """Table mappings implied by column mappings (for work saved before the table level existed): one 1:1
    table mapping per source table -> target table a ticked column mapping links, ticked."""
    seen: dict[tuple[str, str], int] = {}
    for g in col_groups[col_groups.selected.astype(str).str.lower() == "true"].itertuples():
        for s in pl(g.source_nodes):
            for t in pl(g.target_nodes):
                st, tt = c2t.get(s), c2t.get(t)
                if st and tt:
                    seen[(st, tt)] = seen.get((st, tt), 0) + 1
    rows = [group_record(session_id, pair_id, [st], [tt], method="declared" if origin == BASE else "rule", confidence=1.0,
                         reason=f"From {n} column mapping(s)", suggested_status=S.ACCEPTED, selected=True, origin=origin,
                         level=TABLE) for (st, tt), n in seen.items()]
    return pd.DataFrame(rows, columns=S.TABLES["lineage_mapping_groups"])


def _norm(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum())


def blocks(table_groups: pd.DataFrame, tinfo: dict) -> list[dict]:
    """One column-mapping block per ticked table mapping: the columns of its source tables and target tables
    (named table.column when a side has several tables)."""
    out = []
    sel = table_groups[table_groups.selected.astype(str).str.lower() == "true"]
    for g in sel.itertuples():
        side = {}
        for key, ids in (("source", pl(g.source_nodes)), ("target", pl(g.target_nodes))):
            ids = [i for i in ids if i in tinfo]
            multi = len(ids) > 1
            cols = [{**c, "name": f"{short_label(tinfo[i][1])}.{c['name']}" if multi else c["name"]}
                    for i in ids for c in tinfo[i][2]]
            short = display_names({i: tinfo[i][1] for i in ids})
            side[key] = {"id": "|".join(ids), "name": ", ".join(short[i] for i in ids),
                         "full": ", ".join(tinfo[i][1] for i in ids), "cols": cols, "tables": ids}
        out.append({"id": g.group_id, "via": f"{cardinality(len(side['source']['tables']), len(side['target']['tables']))} table mapping",
                    "cardinality": g.cardinality, **side})
    return out


def name_matches(session_id: str, pair_id: str, blks: list[dict], col_groups: pd.DataFrame, auto: float = 0.9) -> pd.DataFrame:
    """1:1 column suggestions by name inside each table-mapping block, for target columns no mapping of the pair
    covers yet: same name (0.95), same name ignoring case, '_' and spaces (0.80)."""
    taken = {t for g in col_groups.itertuples() for t in pl(g.target_nodes)}
    rows = []
    for b in blks:
        src = b["source"]["cols"]
        exact = {c["name"].rsplit(".", 1)[-1].lower(): c["id"] for c in src}
        loose = {_norm(c["name"].rsplit(".", 1)[-1]): c["id"] for c in src}
        for c in b["target"]["cols"]:
            if c["id"] in taken:
                continue
            nm = c["name"].rsplit(".", 1)[-1]
            if nm.lower() in exact:
                s, conf, why = exact[nm.lower()], 0.95, "Same column name"
            elif _norm(nm) in loose:
                s, conf, why = loose[_norm(nm)], 0.95, "Same column name ignoring case and separators"
            else:
                continue
            taken.add(c["id"])
            rows.append(group_record(session_id, pair_id, [s], [c["id"]], method="exact" if why == "Same column name" else "rule",
                                     confidence=conf, reason=why, suggested_status=S.AUTO if conf >= auto else S.REVIEW,
                                     selected=conf >= auto, origin=SUGGESTED))
    return pd.DataFrame(rows, columns=S.TABLES["lineage_mapping_groups"])
