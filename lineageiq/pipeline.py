"""collect -> stitch -> build graph. Also the entry point for a scheduled Databricks Job.

    python -m lineageiq.pipeline --demo
    python -m lineageiq.pipeline            # Databricks, reads env vars (see app.yaml)
"""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from . import overrides as O
from . import pairs as P
from . import schema as S
from . import sessions as SS
from .config import Config
from .demo_data import demo_tables
from .graph import build_graph, end_to_end
from .llm import get_llm, matches_of
from .sampling import make_sampler, profile_estate, profiles_from_df, DEFAULT_EXCLUDE
from .stitch import stitch
from .store import CachedStore, DatabricksStore, MemoryStore


def make_store(cfg: Config):
    """The store for this config, with read caching and change detection in front."""
    if cfg.mode == "demo":
        return CachedStore(MemoryStore(), cfg.workers)
    st = DatabricksStore(cfg.catalog, cfg.schema, cfg.warehouse_id, cfg.owner)
    # tables are created (ensure_schema) by CachedStore.prepare(), which the service runs in the background
    st.ensure_schema()
    return CachedStore(st, cfg.workers)


def collect_powerbi(cfg: Config) -> dict:
    """native: this project's Scanner-API collector; extractor: the built-in extractor (collectors/powerbi_extractor.py), run live;
    fabric: item definitions from PBI_WORKSPACES (workspace access only, no admin settings)."""
    from .collectors.powerbi import PowerBICollector
    from .collectors.powerbi_sheets import PowerBIExtractorCollector

    if cfg.pbi_collector in ("extractor", "sourceiq"):  # "sourceiq" is the older name
        return PowerBIExtractorCollector(cfg).collect()
    if cfg.pbi_collector == "fabric":
        from .collectors.fabric import FabricCollector

        return FabricCollector(cfg).collect() if cfg.pbi_workspaces else {}
    return PowerBICollector(cfg).collect() if cfg.pbi_client_id else {}


def _noop(*_a, **_k) -> None:
    pass


def collect(cfg: Config, store, progress=_noop, systems: set[str] | None = None) -> dict[str, pd.DataFrame]:
    """Collect source metadata into the store (only tables that changed are written). Returns the tables.
    `systems` limits which non-UC systems are read (Unity Catalog is always read)."""
    want = lambda name: systems is None or name in systems  # noqa: E731
    if cfg.mode == "demo":
        out = {n: df for n, df in demo_tables().items() if n in S.COLLECTED}
        if systems is not None:
            skip = {t for sysn, names in P.system_tables().items() if sysn not in systems for t in names}
            out = {n: df for n, df in out.items() if n not in skip}
        store.write_many(out)
        return out
    from .collectors import source_collector
    from .collectors.unity_catalog import UnityCatalogCollector

    S.set_source(cfg.source_name)
    progress("Reading " + " and ".join(s for s in (cfg.source_name, "Power BI") if want(s)) + " metadata" if any(map(want, (cfg.source_name, "Power BI"))) else "Reading metadata", 0.10)
    with ThreadPoolExecutor(2) as ex:  # independent sources run side by side
        f_ora = ex.submit(lambda: source_collector(cfg).collect() if cfg.has_source and want(cfg.source_name) else {})
        f_pbi = ex.submit(lambda: collect_powerbi(cfg) if want("Power BI") else {})
        ora = f_ora.result()
        progress("Reading Unity Catalog metadata and lineage", 0.30)
        known = ora.get("oracle_tables") if "oracle_tables" in ora else store.read("oracle_tables")
        uc = UnityCatalogCollector(cfg, store.query).collect(known)
        pbi = f_pbi.result()
    out = {**ora, **uc, **pbi, **_collect_bi(cfg, store, want, progress)}
    progress("Saving collected metadata", 0.45)
    store.write_many(out)
    return out


def read_live(cfg: Config, store) -> dict[str, int]:
    """Read Databricks' own metadata live (information_schema of the connection's catalog, lineage system
    tables, view SQL) into memory. It is never copied into tables (schema.LIVE_ONLY)."""
    if cfg.mode == "demo":
        out = {n: df for n, df in demo_tables().items() if n in S.LIVE_ONLY}
    else:
        from .collectors.unity_catalog import UnityCatalogCollector

        out = UnityCatalogCollector(cfg, store.query).collect(store.read("oracle_tables"))
    store.write_many(out)
    return {n: len(df) for n, df in out.items()}


def _collect_bi(cfg: Config, store, want, progress=_noop) -> dict[str, pd.DataFrame]:
    """Tableau (Metadata API, or its metadata file) and the configured other tool (metadata file). Both share
    bi_tables / bi_columns, so the rows of a system not read this time are kept as they were."""
    from .collectors.bi_file import BIFileCollector

    got: dict[str, dict[str, pd.DataFrame]] = {}
    if want("Tableau") and (cfg.tableau_server and cfg.tableau_pat_name or cfg.tableau_file):
        progress("Reading Tableau metadata", 0.35)
        if cfg.tableau_server and cfg.tableau_pat_name:
            from .collectors.tableau import TableauCollector

            got["Tableau"] = TableauCollector(cfg.tableau_server, cfg.tableau_site, cfg.tableau_pat_name, cfg.tableau_pat_secret).collect()
        else:
            got["Tableau"] = BIFileCollector("Tableau", cfg.tableau_file).collect()
    if want(cfg.other_name) and cfg.other_collector == "microstrategy" and cfg.mstr_url:
        from .collectors.microstrategy import MicroStrategyCollector

        progress(f"Reading {cfg.other_name} metadata", 0.38)
        got[cfg.other_name] = MicroStrategyCollector(cfg).collect()
    elif want(cfg.other_name) and cfg.other_file:
        progress(f"Reading {cfg.other_name} metadata", 0.38)
        got[cfg.other_name] = BIFileCollector(cfg.other_name, cfg.other_file).collect()
    if not got:
        return {}
    out = {}
    for name in P.BI_TABLES:
        old = store.read(name)
        old = old[~old.system.isin(got)] if len(old) else old
        out[name] = SS.concat(old.reindex(columns=S.TABLES[name]), *[g[name] for g in got.values()]).reindex(columns=S.TABLES[name])
    return out


def load_all(store, collected: dict[str, pd.DataFrame] | None = None) -> dict[str, pd.DataFrame]:
    tables = store.read_many(list(S.TABLES))
    if collected:
        tables.update({n: df.reindex(columns=S.TABLES[n]) for n, df in collected.items()})
    return tables


def stitch_and_graph(cfg: Config, store, collected: dict[str, pd.DataFrame] | None = None, progress=_noop) -> dict[str, int]:
    tables = load_all(store, collected)
    prior = dict(zip(tables["lineage_column_map"].map_id, tables["lineage_column_map"].status))
    profiles = None
    if cfg.sample_matching:
        progress("Sampling column values", 0.55)
        prof = profile_estate(tables, make_sampler(cfg, store, tables), cfg.sample_rows,
                              DEFAULT_EXCLUDE + tuple(cfg.sample_exclude))
        store.write("lineage_sample_profile", prof)
        profiles = profiles_from_df(prof)
    progress("Stitching column lineage", 0.70)
    cmap, queue, evidence = stitch(tables, get_llm(cfg), cfg.auto_threshold, cfg.review_threshold, prior,
                                   profiles, return_evidence=True)
    progress("Building the lineage graph", 0.85)
    cmap, nodes, edges = _graph_with_overrides(tables, cmap)
    written = store.write_many({"lineage_column_map": cmap, "lineage_review_queue": queue,
                                "lineage_match_evidence": evidence, "lineage_nodes": nodes,
                                "lineage_edges": edges, "lineage_end_to_end": end_to_end(nodes, edges)})
    return {"links": len(cmap), "needs_review": len(queue), "nodes": len(nodes), "edges": len(edges),
            "columns_profiled": len(profiles or {}), "data_evidence": len(evidence), "tables_written": len(written)}


def _graph_with_overrides(tables: dict[str, pd.DataFrame], cmap: pd.DataFrame, composed: bool = False):
    """Apply the Lineage Explorer's manual edits to the stitched links, then build the graph."""
    ov = tables.get("lineage_overrides")
    cmap = O.apply_to_cmap(cmap, ov, composed)
    tables["lineage_column_map"] = cmap
    nodes, edges = build_graph(tables)
    manual = O.manual_rows(ov, nodes)
    if not manual.empty:
        cmap = pd.concat([cmap, manual], ignore_index=True) if not cmap.empty else manual
    return cmap, nodes, edges


def _pairs_cfg() -> list[dict]:
    from . import ui_config

    return P.source_pairs(ui_config.load().get("pairs", []))


def in_session_flow(tables: dict[str, pd.DataFrame]) -> bool:
    """True once the session flow is in use (otherwise the older one-shot stitching result is drawn)."""
    return not tables["lineage_sessions"].empty or not tables["lineage_internal"].empty


def compose(tables: dict[str, pd.DataFrame], session: dict, pairs_cfg: list[dict] | None = None):
    """The lineage of an open session: Databricks' own lineage + the ticked mapping groups + the session's
    edits, with only the systems of the session's pairs drawn. Returns (cmap, nodes, edges)."""
    pairs_cfg = pairs_cfg if pairs_cfg is not None else _pairs_cfg()
    sid = session["session_id"]
    groups = tables["lineage_mapping_groups"]
    groups = groups[groups.session_id == sid]
    info = _node_info(tables)
    internal = tables["lineage_internal"].reindex(columns=S.TABLES["lineage_column_map"])
    cmap = SS.concat(internal, SS.expand(groups, info)).reindex(columns=S.TABLES["lineage_column_map"])
    cmap = cmap.drop_duplicates("map_id").reset_index(drop=True)
    gated = P.gate(tables, SS.systems_of(pairs_cfg, SS.pl(session["pair_ids"])))
    gated["lineage_overrides"] = O.for_session(tables["lineage_overrides"], sid)
    return _graph_with_overrides(gated, cmap, composed=True)


def cmap_from_graph(nodes: pd.DataFrame, edges: pd.DataFrame) -> pd.DataFrame:
    """lineage_column_map rows for a saved version, from its stored nodes and column edges."""
    nd = {r["node_id"]: r for r in nodes.to_dict("records")}
    e = edges[(edges.level == "column") & ~edges.method.isin(["declared", "expression"])]
    rows = []
    for r in e.itertuples():
        a, b = nd.get(r.source_node, {}), nd.get(r.target_node, {})
        pa, pb = nd.get(a.get("parent_id") or "", {}), nd.get(b.get("parent_id") or "", {})
        rows.append({"map_id": S.map_id(r.source_node, r.target_node), "source_node": r.source_node,
                     "target_node": r.target_node, "source_system": a.get("system", ""), "source_table": pa.get("name", ""),
                     "source_column": a.get("name", ""), "tgt_system": b.get("system", ""), "tgt_table": pb.get("name", ""),
                     "tgt_column": b.get("name", ""), "method": r.method, "confidence": r.confidence, "status": r.status,
                     "reason": r.reason, "group_id": r.group_id})
    return pd.DataFrame(rows, columns=S.TABLES["lineage_column_map"])


def live_versions(tables: dict[str, pd.DataFrame], pairs_cfg: list[dict] | None = None) -> dict[str, int]:
    """lineage_id -> its latest version, for every lineage not deleted."""
    known = SS.lineages(tables["lineage_registry"], tables["lineage_versions"], pairs_cfg if pairs_cfg is not None else _pairs_cfg())
    out = {lid: SS.lineage_latest(tables["lineage_versions"], lid) for lid, x in known.items() if not x["deleted"]}
    return {k: v for k, v in out.items() if v}


def union_graph(tables: dict[str, pd.DataFrame], latest: dict[str, int]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Several saved versions drawn as one graph (shared tables and columns appear once)."""
    parts = [saved_graph(tables, v) for v in sorted(set(latest.values()))]
    nodes = SS.concat(*[n for n, _ in parts]).drop_duplicates("node_id").reset_index(drop=True)
    edges = SS.concat(*[e for _, e in parts]).drop_duplicates(["source_node", "target_node", "level"]).reset_index(drop=True)
    return nodes.reindex(columns=S.TABLES["lineage_nodes"]), edges.reindex(columns=S.TABLES["lineage_edges"])


def saved_graph(tables: dict[str, pd.DataFrame], version: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    n, e = tables["lineage_saved_nodes"], tables["lineage_saved_edges"]
    n = n[n.version.astype(str) == str(version)].drop(columns=["version"]).reindex(columns=S.TABLES["lineage_nodes"])
    e = e[e.version.astype(str) == str(version)].drop(columns=["version"]).reindex(columns=S.TABLES["lineage_edges"])
    return n.reset_index(drop=True), e.reset_index(drop=True)


def rebuild(store, changed: dict[str, pd.DataFrame] | None = None) -> None:
    """Rebuild the working graph (lineage_nodes / lineage_edges / lineage_column_map) from what is stored plus
    `changed` (tables edited by the caller, saved here in the same parallel batch). The working graph is every
    saved lineage together (the latest version of each one not deleted); before the first save, Databricks'
    own lineage only. A draft's preview is composed on demand (compose), never stored here."""
    changed = changed or {}
    tables = load_all(store)
    tables.update(changed)
    if in_session_flow(tables):
        latest = live_versions(tables)
        if latest:
            nodes, edges = union_graph(tables, latest)
            cmap = cmap_from_graph(nodes, edges)
        else:
            cmap, nodes, edges = compose(tables, {"session_id": "-", "pair_ids": "[]"})
    else:
        cmap, nodes, edges = _graph_with_overrides(tables, tables["lineage_column_map"])
    store.write_many({**changed, "lineage_column_map": cmap, "lineage_nodes": nodes, "lineage_edges": edges,
                      "lineage_end_to_end": end_to_end(nodes, edges)})


def _stitch_for(cfg: Config, tables: dict[str, pd.DataFrame], keep: set[str], llm: bool = True) -> pd.DataFrame:
    """Stitch only the systems in `keep` (Unity Catalog always); the others are emptied first.
    Sample-data matching is not used in the session flow; the IntelliMap review replaces it."""
    cmap, _ = stitch(P.gate(tables, keep), get_llm(cfg) if llm else None, cfg.auto_threshold, cfg.review_threshold, {})
    return cmap


def refresh_metadata(cfg: Config, store, progress=_noop) -> dict[str, int]:
    """Refresh: re-read metadata from every system and Databricks' own lineage. Saved versions never change;
    mapping groups are never re-generated here, so no LLM calls are made."""
    collected = collect(cfg, store, progress)
    tables = load_all(store, collected)
    progress("Updating lineage inside Databricks", 0.70)
    internal = SS.internal_rows(_stitch_for(cfg, tables, {P.HUB}, llm=False))
    progress("Building the lineage graph", 0.85)
    rebuild(store, {"lineage_internal": internal})
    return _counts(store)


def _open(tables, sid: str, step: str | None = None) -> dict:
    sess = SS.session_row(tables["lineage_sessions"], sid)
    if sess["status"] == SS.SAVED:
        raise SS.Locked(f"Version {sess['version']} is saved and cannot be edited. Start a new version to change it.")
    if step and sess["status"] != step:
        raise SS.Locked(f"Version {sess['version']} is in {sess['status']}, not {step}.")
    return sess


def _start_pair_names(base, pair_ids, base_pairs, orig_name, part_name) -> dict:
    """An edit starts with the names of the saved version. When a side is being added, the saved part keeps the saved
    lineage's name and the new part gets the name given for the combined lineage."""
    names = dict(SS.pair_names(base))
    if part_name:
        for p in pair_ids:
            names.setdefault(p, orig_name if p in base_pairs else part_name)
    return names


def start_session(store, lineage: dict, pairs_cfg: list[dict] | None = None, note: str = "") -> dict:
    """Open a draft of a named lineage (Source -> Databricks -> Target).
    lineage = {"lineage_id": ...} edits that lineage: its latest version's mapping groups and edits are copied
    in, ticked, and its table mappings stay approved. lineage = {"name", "source", "target"} starts a new one
    (its id is given now, its registry row is written when it is saved). One draft at a time."""
    _refresh_shared(store)
    pairs_cfg = pairs_cfg if pairs_cfg is not None else _pairs_cfg()
    tables = load_all(store)
    cur = SS.open_session(tables["lineage_sessions"])
    if cur is not None:
        raise ValueError(f"'{SS._s(cur.get('lineage_name')) or 'A lineage'}' is being built. Save or discard it first.")
    versions = tables["lineage_versions"]
    lid = SS._s(lineage.get("lineage_id"))
    part_name, orig_name = "", ""
    if lid:
        known = SS.lineages(tables["lineage_registry"], versions, pairs_cfg)
        if lid not in known or known[lid]["deleted"]:
            raise KeyError(lid)
        info = known[lid]
        name = orig_name = info["name"]
        source, target = SS.end_of(info["source"]), SS.end_of(info["target"])
        latest = SS.lineage_latest(versions, lid)
        # add to an existing lineage: the missing end is filled with the other direction
        add_s, add_t = SS.end_of(lineage.get("source")), SS.end_of(lineage.get("target"))
        for have, add, side in ((source, add_s, "source"), (target, add_t, "target")):
            if add and have and have != add:
                raise ValueError(f"'{name}' already has the {side} {have}. Add the other direction, or create a new lineage.")
        if (add_s and not source) or (add_t and not target):
            # adding a side leaves the saved lineage untouched: the combined path is a new lineage that needs its own name
            new_name = SS._s(lineage.get("name")).strip()
            if not new_name:
                raise ValueError("Give the combined lineage a name.")
            if any(x["name"].lower() == new_name.lower() and not x["deleted"] for x in known.values()):
                raise ValueError(f"A lineage named '{new_name}' already exists. Pick another name.")
            part_name, name = new_name, new_name
        source, target = add_s or source, add_t or target
    else:
        source, target = SS.end_of(lineage.get("source")), SS.end_of(lineage.get("target"))
        name = SS._s(lineage.get("name")).strip() or SS.default_name(source, target)
        lid, latest = SS.new_lineage_id(name), 0
    # "Databricks" on both sides (given explicitly) is a Unity Catalog to Unity Catalog lineage
    uc_both = not lineage.get("lineage_id") and SS._s(lineage.get("source")).strip() == P.HUB and SS._s(lineage.get("target")).strip() == P.HUB
    pair_ids = SS.pairs_for(pairs_cfg, P.HUB if uc_both else source, P.HUB if uc_both else target)
    base = SS.version_row(versions, latest) if latest else None
    base_pairs = [p for p in SS.pl(base["pairs"]) if p in pair_ids] if base else []
    version = SS.latest_version(versions) + 1  # a global id; the lineage's own number is its revision
    sid = f"s{version}-{SS.now().replace(':', '').replace('-', '')[:15]}"
    groups = tables["lineage_mapping_groups"]
    copied = SS.base_groups(tables["lineage_saved_groups"], latest, sid) if base else groups.iloc[0:0]
    copied = copied[copied.pair_id.isin(pair_ids)] if len(copied) else copied
    parked_mask = (groups.session_id.fillna("") == SS.PARKED) & groups.pair_id.isin([p for p in pair_ids if p not in base_pairs])
    parked = groups[parked_mask].copy()  # kept aside by an earlier draft of the same pair
    parked["session_id"] = sid
    groups = SS.concat(groups[~parked_mask], copied, parked)
    ov = O.frame(tables["lineage_overrides"])
    if base:
        mine = O.for_session(ov, base["session_id"]).copy()
        mine["session_id"] = sid
        ov = SS.concat(ov, mine)
    if base and len(copied):  # versions saved before the table level: their table mappings follow from the columns
        c2t = SS.col_tables(_table_info(tables))
        extra = [SS.derive_table_groups(sid, bp, SS.columns_only(copied[copied.pair_id == bp]), c2t, SS.BASE)
                 for bp in base_pairs if SS.tables_only(copied[copied.pair_id == bp]).empty]
        groups = SS.concat(groups, *extra)
    row = {"session_id": sid, "version": str(version), "base_version": str(latest) if latest else "",
           "pair_ids": SS.jl(pair_ids), "status": SS.DRAFT, "created_at": SS.now(), "saved_at": None, "saved_by": None,
           "note": note or ("Edits the saved lineage" if base else "A new lineage"),
           "tables_approved": SS.jl(base_pairs),  # pairs of the base version keep their approved table mapping
           "lineage_id": lid, "lineage_name": name, "source_system": source, "target_system": target,
           "pair_names": json.dumps(_start_pair_names(base, pair_ids, base_pairs, orig_name, part_name)) if base else ""}  # an edit starts with the names of the saved version
    sessions = SS.concat(SS.frame(tables["lineage_sessions"], "lineage_sessions"), pd.DataFrame([row]))
    store.write_many({"lineage_sessions": sessions, "lineage_mapping_groups": groups, "lineage_overrides": ov})
    return row


def suggest(cfg: Config, store, sid: str, pair: dict, progress=_noop) -> dict[str, int]:
    """Suggest mapping groups between the two systems of `pair` (rules, SQL, AI). Earlier ticks, notes and
    decisions are kept; nothing is drawn until the session goes to preview."""
    tables = load_all(store)
    _open(tables, sid)
    systems = {pair["source"], pair["target"]}
    collected = collect(cfg, store, progress, systems=systems - {P.HUB})
    tables = load_all(store, collected)
    progress(f"Suggesting mappings {pair['source']} → {pair['target']}", 0.60)
    cmap = _stitch_for(cfg, tables, systems | {P.HUB})
    cross = cmap[(cmap.source_system == pair["source"]) & (cmap.tgt_system == pair["target"])]
    cross = _extra_cross(cfg, tables, pair, cross)
    groups = tables["lineage_mapping_groups"]
    mine = (groups.session_id == sid) & (groups.pair_id == pair["id"])
    tinfo = _table_info(tables)
    llm = get_llm(cfg)
    progress("Scoring table pairs", 0.70)
    # the AI scores the columns of every table mapping the person has ticked, even when nothing declared the link
    cross = SS.concat(cross, _approved_pairs_cross(cfg, llm, tinfo, SS.tables_only(groups[mine]), cross))
    fresh_cols = SS.suggestion_groups(sid, pair["id"], cross)
    fresh_tables = SS.table_suggestions(sid, pair, P.table_pairs(pair, tables), cross, tinfo, cfg.auto_threshold)
    fresh_tables = _ai_score_tables(cfg, llm, tinfo, fresh_tables)
    fresh = SS.concat(fresh_tables, fresh_cols)
    merged = SS.merge(groups[mine], fresh)
    progress("Saving suggestions", 0.90)
    rebuild(store, {"lineage_mapping_groups": SS.concat(groups[~mine], merged),
                    "lineage_internal": SS.internal_rows(cmap)})
    return {"suggested": len(fresh), "tables": len(fresh_tables), "auto_ticked": int((fresh.selected == "true").sum()),
            "kept_from_before": int(len(merged) - len(fresh))}


_TABLE_AI = (
    "You decide which database tables hold the same business data: one is a copy, landing, staging or renamed "
    "version of the other. Judge by the column names and types, not the table name alone. Be conservative: "
    "list a pair only when the tables clearly hold the same data; leave out the rest. "
    'Reply with JSON only: {"matches":[{"source":"<source table>","target":"<target table>",'
    '"confidence":<0..1>,"reason":"<one short sentence>"}]}'
)


def _is_guess(r) -> bool:
    """A table suggestion made from names / shared columns alone (nothing declared it): the AI judges these."""
    return r["method"] == "rule" and (SS._s(r["reason"]).startswith("Similar table name") or SS._s(r["reason"]).endswith("column names in common"))


def _ai_score_tables(cfg: Config, llm, tinfo: dict, fresh: pd.DataFrame) -> pd.DataFrame:
    """The AI scores the guessed table pairs on their columns: a pair it confirms gets its confidence and
    reason; one it does not confirm stays as the rule-based guess, marked "not confirmed by the AI". Without an AI (the offline heuristic) or when a call fails,
    the rule-based guesses stay as they are."""
    if fresh is None or fresh.empty or llm.name.startswith("heuristic"):
        return fresh
    recs = fresh.to_dict("records")
    guess = [r for r in recs if _is_guess(r)]
    if not guess:
        return fresh
    cols = lambda tid: [{"name": c["name"], "type": c["dtype"]} for c in tinfo[tid][2][:40]]
    by_src: dict[str, list[str]] = {}
    for r in guess:
        by_src.setdefault(SS.pl(r["source_nodes"])[0], []).append(SS.pl(r["target_nodes"])[0])
    label = lambda tid: tinfo[tid][1]
    verdict: dict[tuple[str, str], tuple[float, str]] = {}
    failed = False
    items = list(by_src.items())
    for i in range(0, len(items), 5):  # a few source tables per call
        chunk = items[i:i + 5]
        user = json.dumps([{"source": label(s), "columns": cols(s),
                            "candidates": [{"target": label(t), "columns": cols(t)} for t in ts]} for s, ts in chunk], separators=(",", ":"))
        try:
            resp = llm.complete_json(_TABLE_AI, user)
        except Exception:
            failed = True
            continue
        s_by, t_by = {label(s): s for s, _ in chunk}, {label(t): t for _, ts in chunk for t in ts}
        for m in matches_of(resp):
            s, t = s_by.get(m.get("source")), t_by.get(m.get("target"))
            try:
                conf = max(0.0, min(0.95, float(m.get("confidence", 0))))
            except (TypeError, ValueError):
                continue
            if s and t and t in dict(chunk)[s]:
                verdict[(s, t)] = (conf, SS._s(m.get("reason")))
    if failed and not verdict:
        return fresh
    out = []
    for r in recs:
        if not _is_guess(r):
            out.append(r)
            continue
        key = (SS.pl(r["source_nodes"])[0], SS.pl(r["target_nodes"])[0])
        if key not in verdict:  # the AI did not confirm it: kept as the rule-based guess, marked, for a person to judge
            out.append({**r, "reason": f"{SS._s(r['reason'])} · not confirmed by the AI"})
            continue
        conf, why = verdict[key]
        out.append({**r, "method": "ai", "confidence": round(conf, 2), "reason": f"{why} [{llm.name}]".strip(),
                    "suggested_status": S.AUTO if conf >= cfg.auto_threshold else S.REVIEW, "selected": "false"})
    return pd.DataFrame(out, columns=S.TABLES["lineage_mapping_groups"])


def _approved_pairs_cross(cfg: Config, llm, tinfo: dict, tgroups: pd.DataFrame, cross: pd.DataFrame) -> pd.DataFrame:
    """Column matches (rules, then the AI) inside each ticked table mapping that the matching so far did not
    cover: the columns of its source tables against the columns of its target tables."""
    from .stitch.engine import match_columns

    empty = pd.DataFrame(columns=S.TABLES["lineage_column_map"])
    if tgroups is None or tgroups.empty:
        return empty
    c2t = SS.col_tables(tinfo)
    covered = {(c2t.get(a), c2t.get(b)) for a, b in zip(cross.source_node, cross.target_node)} if len(cross) else set()
    done, out = set(), []
    for g in tgroups[tgroups.selected.astype(str).str.lower() == "true"].itertuples():
        for s in SS.pl(g.source_nodes):
            for t in SS.pl(g.target_nodes):
                if (s, t) in covered or (s, t) in done or s not in tinfo or t not in tinfo:
                    continue
                done.add((s, t))
                (ssys, slab, scols), (tsys, tlab, tcols) = tinfo[s], tinfo[t]
                sid_by, tid_by = {c["name"]: c["id"] for c in scols}, {c["name"]: c["id"] for c in tcols}
                out.append(match_columns(
                    [(c["name"], c["dtype"]) for c in scols], [(c["name"], c["dtype"]) for c in tcols],
                    lambda c, slab=slab, ssys=ssys, sid_by=sid_by: (ssys, slab, c, sid_by[c]),
                    lambda c, tlab=tlab, tsys=tsys, tid_by=tid_by: (tsys, tlab, c, tid_by[c]),
                    llm, cfg.auto_threshold, cfg.review_threshold))
    return SS.concat(*out) if out else empty


def _extra_cross(cfg: Config, tables: dict[str, pd.DataFrame], pair: dict, cross: pd.DataFrame) -> pd.DataFrame:
    """Column suggestions for systems the stitcher does not know (Tableau, other BI tools), as stitch-shaped
    rows: the source column the tool declares (1.0), else the same name in the declared source table."""
    if not (pair["source"] == P.HUB and P.is_bi(pair["target"])):
        return cross
    system = pair["target"]
    uc: dict[str, dict[str, str]] = {}
    for r in tables["uc_columns"].itertuples():
        uc.setdefault(r.table_fqn.lower(), {})[r.column_name.lower()] = r.column_name.lower()
    src = {(r.container, r.table_name): SS._s(r.source_table).lower() for r in tables["bi_tables"].itertuples() if r.system == system}
    rows = []
    for c in tables["bi_columns"][tables["bi_columns"].system == system].itertuples():
        st = src.get((c.container, c.table_name), "")
        cols = uc.get(st)
        if not cols:
            continue
        want = SS._s(c.source_column).lower()
        if want and want in cols:
            sc, method, conf, why = want, "declared", 1.0, f"Declared source column in {system}"
        elif c.column_name.lower() in cols:
            sc, method, conf, why = c.column_name.lower(), "exact", 0.95, "Same column name"
        else:
            loose = {"".join(ch for ch in k if ch.isalnum()): k for k in cols}
            k = "".join(ch for ch in c.column_name.lower() if ch.isalnum())
            if k not in loose:
                continue
            sc, method, conf, why = loose[k], "rule", 0.95, "Same column name ignoring case and separators"
        s_id, t_id = S.uc_col(st, sc), S.bi_col(system, c.container, c.table_name, c.column_name)
        rows.append({"map_id": S.map_id(s_id, t_id), "source_node": s_id, "target_node": t_id, "source_system": P.HUB,
                     "source_table": st, "source_column": sc, "tgt_system": system, "tgt_table": f"{c.container}/{c.table_name}",
                     "tgt_column": c.column_name, "method": method, "confidence": conf,
                     "status": S.AUTO if conf >= cfg.auto_threshold else S.REVIEW, "reason": why, "group_id": ""})
    extra = pd.DataFrame(rows, columns=S.TABLES["lineage_column_map"])
    return SS.concat(cross.reindex(columns=S.TABLES["lineage_column_map"]), extra).drop_duplicates("map_id")


def suggest_tables(cfg: Config, store, sid: str, pair: dict) -> dict[str, int]:
    """Table-mapping suggestions without running the stitcher (no AI calls): declared links, the tables the
    pair's column mappings already link, and same-named tables."""
    tables = load_all(store)
    _open(tables, sid)
    tinfo = _table_info(tables)
    groups = tables["lineage_mapping_groups"]
    mine = (groups.session_id == sid) & (groups.pair_id == pair["id"])
    cols = SS.columns_only(groups[mine])
    cross = pd.DataFrame([{"source_node": s, "target_node": t, "confidence": float(g.confidence or 0)}
                          for g in cols.itertuples() for s in SS.pl(g.source_nodes) for t in SS.pl(g.target_nodes)],
                         columns=["source_node", "target_node", "confidence"])
    fresh = SS.table_suggestions(sid, pair, P.table_pairs(pair, tables), cross, tinfo, cfg.auto_threshold)
    derived = SS.derive_table_groups(sid, pair["id"], cols, SS.col_tables(tinfo), SS.SUGGESTED)
    fresh = SS.concat(fresh[~fresh.group_id.isin(derived.group_id)], derived)
    merged = SS.merge(SS.tables_only(groups[mine]), fresh)
    rebuild(store, {"lineage_mapping_groups": SS.concat(groups[~(mine & SS.is_table(groups))], merged)})
    return {"tables": len(merged)}


def save_tables(cfg: Config, store, sid: str, pair: dict, rows: list[dict], approve: bool = False) -> dict:
    """Save the table mapping of one pair: rows = [{group_id?, sources: [table ids], targets: [...], transform,
    selected}]. approve=True marks the pair's table mapping approved, which opens its column mapping (one block
    per ticked table mapping, with same-name column suggestions for columns nothing maps yet)."""
    tables = load_all(store)
    sess = _open(tables, sid, SS.DRAFT)
    if pair["id"] not in SS.pl(sess["pair_ids"]):
        raise KeyError(pair["id"])
    tinfo = _table_info(tables)
    groups = tables["lineage_mapping_groups"]
    mine = (groups.session_id == sid) & (groups.pair_id == pair["id"])
    by_id = {r["group_id"]: r for r in SS.tables_only(groups[mine]).to_dict("records")}
    out: dict[str, dict] = {}
    dropped = 0
    for r in rows:
        srcs = [x for x in dict.fromkeys(r.get("sources") or []) if x]
        tgts = [x for x in dict.fromkeys(r.get("targets") or []) if x]
        if not srcs or not tgts:
            continue
        if any(n not in tinfo for n in srcs + tgts):  # a stale suggestion: a table that is no longer (or never was) read
            dropped += 1
            continue
        bad = [n for n in srcs if tinfo[n][0] != pair["source"]] + [n for n in tgts if tinfo[n][0] != pair["target"]]
        if bad:
            raise ValueError(f"{', '.join(tinfo[n][1] for n in bad)}: not a {pair['source']} → {pair['target']} table.")
        gid = SS.group_id(srcs, tgts)
        old = by_id.get(gid) or by_id.get(r.get("group_id") or "")
        if old is not None and old["group_id"] == gid:
            rec = dict(old)
        else:
            rec = SS.group_record(sid, pair["id"], srcs, tgts, method="manual", level=SS.TABLE,
                                  reason="Mapped in IntelliMap" if old is None else (SS._s(old["reason"]) + " (edited)").strip())
        rec["transform"] = (r.get("transform") or "").strip()
        rec["selected"] = str(bool(r.get("selected"))).lower()
        out[gid] = rec
    new = pd.DataFrame(list(out.values()), columns=S.TABLES["lineage_mapping_groups"])
    ticked = int((new.selected == "true").sum())
    if approve and not ticked:
        raise ValueError("Tick at least one table mapping before approving.")
    cols = SS.columns_only(groups[mine])
    changed = {}
    added = 0
    if approve:
        names = SS.name_matches(sid, pair["id"], SS.blocks(new, tinfo), cols, cfg.auto_threshold)
        added = len(names)
        cols = SS.concat(cols, names)
        done = [x for x in SS.tables_approved(sess) if x != pair["id"]] + [pair["id"]]
        changed["lineage_sessions"] = SS.update_session(tables["lineage_sessions"], sid, tables_approved=SS.jl(done))
    changed["lineage_mapping_groups"] = SS.concat(groups[~mine], new, cols)
    rebuild(store, changed)
    return {"tables": len(new), "ticked": ticked, "approved": approve, "column_suggestions": added, "dropped": dropped}


def reopen_tables(store, sid: str, pid: str) -> dict:
    """Back to the table mapping of a pair (its column mappings are kept)."""
    tables = load_all(store)
    sess = _open(tables, sid, SS.DRAFT)
    done = [x for x in SS.tables_approved(sess) if x != pid]
    rebuild(store, {"lineage_sessions": SS.update_session(tables["lineage_sessions"], sid, tables_approved=SS.jl(done))})
    return {"session_id": sid, "tables_approved": done}


def save_groups(store, sid: str, pair: dict, rows: list[dict], approve: bool = False) -> dict[str, int]:
    """Save the IntelliMap of one pair: rows = [{group_id?, sources: [...], targets: [...], transform, selected}].
    The session's groups of that pair become exactly these rows. approve=True also moves the session to
    preview (the lineage is built from the ticked groups and shown in the Lineage Explorer)."""
    tables = load_all(store)
    sess = _open(tables, sid)
    if sess["status"] == SS.PREVIEW:
        raise SS.Locked("Go back to mapping before changing the mappings.")
    if pair["id"] not in SS.pl(sess["pair_ids"]):
        raise KeyError(pair["id"])
    if pair["id"] not in SS.tables_approved(sess):
        raise SS.Locked("Approve the table mapping of this pair first.")
    if approve:
        todo = [p for p in SS.pl(sess["pair_ids"]) if p not in SS.tables_approved(sess)]
        if todo:
            raise SS.Locked(f"Approve the table mapping of {', '.join(todo)} first.")
    groups = tables["lineage_mapping_groups"]
    mine = (groups.session_id == sid) & (groups.pair_id == pair["id"]) & ~SS.is_table(groups)
    by_id = {r["group_id"]: r for r in groups[mine].to_dict("records")}
    info = _node_info(tables)
    out: dict[str, dict] = {}
    for r in rows:
        srcs = [x for x in dict.fromkeys(r.get("sources") or []) if x]
        tgts = [x for x in dict.fromkeys(r.get("targets") or []) if x]
        if not srcs or not tgts:
            continue
        for n in srcs + tgts:
            if n not in info:
                raise KeyError(n)
        bad = [n for n in srcs if info[n][0] != pair["source"]] + [n for n in tgts if info[n][0] != pair["target"]]
        if bad:
            raise ValueError(f"{', '.join(info[n][2] for n in bad)}: not a {pair['source']} → {pair['target']} column.")
        gid = SS.group_id(srcs, tgts)
        old = by_id.get(gid) or by_id.get(r.get("group_id") or "")
        if old is not None and old["group_id"] == gid:
            rec = dict(old)
        else:  # new or edited (chips added / removed): a user group, keeping what it was made from
            rec = SS.group_record(sid, pair["id"], srcs, tgts, reason="Mapped in IntelliMap" if old is None else
                                  (SS._s(old["reason"]) + " (edited)").strip(), method="manual")
        rec["transform"] = (r.get("transform") or "").strip()
        rec["selected"] = str(bool(r.get("selected"))).lower()
        out[gid] = rec
    new = pd.DataFrame(list(out.values()), columns=S.TABLES["lineage_mapping_groups"])
    changed = {"lineage_mapping_groups": SS.concat(groups[~mine], new)}
    if approve:
        changed["lineage_sessions"] = SS.update_session(tables["lineage_sessions"], sid, status=SS.PREVIEW)
    rebuild(store, changed)
    return {"groups": len(new), "ticked": int((new.selected == "true").sum()), "status": SS.PREVIEW if approve else sess["status"]}


def set_pair_name(store, sid: str, pid: str, name: str) -> dict:
    """Give one part of the lineage (e.g. source -> Databricks) a name; an empty name goes back to the default."""
    tables = load_all(store)
    sess = _open(tables, sid)
    if pid not in SS.pl(sess["pair_ids"]):
        raise KeyError(pid)
    names = SS.pair_names(sess)
    if name.strip():
        names[pid] = name.strip()[:120]
    else:
        names.pop(pid, None)
    rebuild(store, {"lineage_sessions": SS.update_session(tables["lineage_sessions"], sid, pair_names=json.dumps(names))})
    return {"pair_id": pid, "name": names.get(pid, "")}


def set_step(store, sid: str, step: str) -> dict:
    """Move an open session between draft (mapping) and preview."""
    tables = load_all(store)
    sess = _open(tables, sid)
    todo = [p for p in SS.pl(sess["pair_ids"]) if p not in SS.tables_approved(sess)]
    if step == SS.PREVIEW and todo:
        raise SS.Locked(f"Approve the table mapping of {', '.join(todo)} first.")
    rebuild(store, {"lineage_sessions": SS.update_session(tables["lineage_sessions"], sid, status=step)})
    return {"session_id": sid, "status": step}


def decide_group(store, sid: str, gid: str, accept: bool) -> dict:
    """Review queue: accept ticks a suggested group, reject unticks it; both take it off the queue."""
    tables = load_all(store)
    sess = _open(tables, sid)
    groups = tables["lineage_mapping_groups"].copy()
    hit = (groups.session_id == sid) & (groups.group_id == gid)
    if not hit.any():
        raise KeyError(gid)
    groups.loc[hit, "selected"] = str(accept).lower()
    groups.loc[hit, "suggested_status"] = S.ACCEPTED if accept else S.REJECTED
    rebuild(store, {"lineage_mapping_groups": groups})
    return {"group_id": gid, "selected": accept, "status": sess["status"]}


def _refresh_shared(store) -> list[str]:
    """Saved lineage is shared: re-read it from Databricks so a new version number or name is checked against what
    everybody has saved, not against what this app copy read when it started."""
    return store.refresh(sorted(S.APPEND_ONLY)) if hasattr(store, "refresh") else []


def save_version(store, sid: str, saved_by: str = "", snapshot: bool = True, name: str | None = None,
                 as_new: bool = False, catalog: str = "") -> dict:
    """Store the previewed lineage: append-only rows (never updated or deleted) plus a JSON snapshot in the
    Unity Catalog volume. The session is locked from then on.
    Saves a new version of the session's lineage (a new lineage: its first version, under `name`); a changed
    `name` renames it. as_new ("Save as") stores it as a new lineage under `name`, the original untouched."""
    _refresh_shared(store)  # other people may have saved meanwhile
    tables = load_all(store)
    sess = _open(tables, sid, SS.PREVIEW)
    v = int(sess["version"])
    latest = SS.latest_version(tables["lineage_versions"])
    if v <= latest:  # someone else saved while this was being built: this one becomes the next version
        v = latest + 1
    known = SS.lineages(tables["lineage_registry"], tables["lineage_versions"], _pairs_cfg())
    lid = SS.lineage_of(sess.get("lineage_id"))
    source, target = SS._s(sess.get("source_system")), SS._s(sess.get("target_system"))
    if not source or not target:  # a draft opened before lineages had names
        source, target = SS.ends(_pairs_cfg(), SS.pl(sess["pair_ids"]))
    name = (name or "").strip() or SS._s(sess.get("lineage_name")) or (known.get(lid) or {}).get("name") or SS.default_name(source, target)
    events = []
    if lid in known and (SS.end_of(known[lid]["source"]), SS.end_of(known[lid]["target"])) != (SS.end_of(source), SS.end_of(target)):
        as_new = True  # a lineage that gained a side is saved as a new lineage; the original stays as it is
    if as_new:
        if any(x["name"].lower() == name.lower() and not x["deleted"] for x in known.values()):
            raise ValueError(f"A lineage named '{name}' already exists. Pick another name for the copy.")
        lid = SS.new_lineage_id(name)
    if as_new or lid not in known:
        events.append(SS.registry_row(lid, SS.CREATED, name, source, target, catalog, saved_by))
    else:
        if (SS.end_of(known[lid]["source"]), SS.end_of(known[lid]["target"])) != (SS.end_of(source), SS.end_of(target)):
            events.append(SS.registry_row(lid, SS.EXTENDED, name, source, target, catalog, saved_by))  # also carries the name
        elif known[lid]["name"] != name:
            events.append(SS.registry_row(lid, SS.RENAMED, name, by=saved_by))
    revision = len(SS.lineage_versions(tables["lineage_versions"], lid)) + 1
    cmap, nodes, edges = compose(tables, sess)
    groups = tables["lineage_mapping_groups"]
    sg = SS.saved_groups_rows(v, groups[groups.session_id == sid])
    saved_at = SS.now()
    snap_path = ""
    if snapshot:
        doc = {"version": v, "lineage_id": lid, "lineage_name": name, "revision": revision, "source": source,
               "target": target, "session_id": sid, "base_version": sess["base_version"], "pairs": SS.pl(sess["pair_ids"]),
               "saved_at": saved_at, "saved_by": saved_by,
               "groups": sg.assign(source_nodes=[SS.pl(x) for x in sg.source_nodes],
                                   target_nodes=[SS.pl(x) for x in sg.target_nodes]).to_dict("records"),
               "nodes": nodes.to_dict("records"), "edges": edges.to_dict("records")}
        try:
            snap_path = store.snapshot(f"v{v}.json", json.dumps(doc, default=str, separators=(",", ":")).encode())
        except Exception as e:  # the tables are the record; a failed snapshot is reported, not fatal
            snap_path = f"(snapshot failed: {e})"[:400]
    ver = pd.DataFrame([{"version": str(v), "session_id": sid, "base_version": "" if as_new else sess["base_version"],
                         "pairs": sess["pair_ids"], "saved_at": saved_at, "saved_by": saved_by,
                         "group_count": float(len(sg)), "edge_count": float(len(edges)), "snapshot_path": snap_path,
                         "lineage_id": lid, "revision": str(revision), "lineage_name": name,
                         "pair_names": json.dumps(SS.pair_names(sess))}])
    for tname, df in (("lineage_saved_groups", sg), ("lineage_saved_nodes", nodes.assign(version=str(v))),
                      ("lineage_saved_edges", edges.assign(version=str(v)))):
        store.append(tname, df.reindex(columns=S.TABLES[tname]))
    if events:
        store.append("lineage_registry", pd.DataFrame(events).reindex(columns=S.TABLES["lineage_registry"]))
    store.append("lineage_versions", ver.reindex(columns=S.TABLES["lineage_versions"]))  # last: marks the save complete
    sessions = SS.update_session(tables["lineage_sessions"], sid, version=str(v), status=SS.SAVED, saved_at=saved_at, saved_by=saved_by,
                                 lineage_id=lid, lineage_name=name)
    rebuild(store, {"lineage_sessions": sessions})
    return {"version": v, "lineage_id": lid, "name": name, "revision": revision, "groups": len(sg), "edges": len(edges),
            "nodes": len(nodes), "snapshot_path": snap_path, "saved_at": saved_at, "saved_by": saved_by}


def delete_lineage(store, lid: str, by: str = "", pairs_cfg: list[dict] | None = None) -> dict:
    """Delete a saved lineage: a 'deleted' registry event. It disappears from the app; its saved rows stay in
    the append-only tables. An open draft of it is discarded."""
    tables = load_all(store)
    known = SS.lineages(tables["lineage_registry"], tables["lineage_versions"], pairs_cfg if pairs_cfg is not None else _pairs_cfg())
    if lid not in known or known[lid]["deleted"]:
        raise KeyError(lid)
    sess = SS.open_session(tables["lineage_sessions"])
    if sess is not None and SS.lineage_of(sess.get("lineage_id")) == lid:
        discard_session(store, sess["session_id"])
    store.append("lineage_registry", pd.DataFrame([SS.registry_row(lid, SS.DELETED, known[lid]["name"], by=by)])
                 .reindex(columns=S.TABLES["lineage_registry"]))
    rebuild(store)
    return {"deleted": lid, "name": known[lid]["name"]}


def discard_session(store, sid: str) -> dict:
    """Drop an open (unsaved) session. Groups of the pair it added are kept aside for the next try."""
    tables = load_all(store)
    _open(tables, sid)
    groups = tables["lineage_mapping_groups"]
    mine = groups[groups.session_id == sid]
    keep = mine[mine.origin != SS.BASE].copy()
    keep["session_id"] = SS.PARKED
    ov = O.frame(tables["lineage_overrides"])
    sessions = SS.frame(tables["lineage_sessions"], "lineage_sessions")
    rebuild(store, {"lineage_sessions": sessions[sessions.session_id != sid].reset_index(drop=True),
                    "lineage_mapping_groups": SS.concat(groups[groups.session_id != sid], keep),
                    "lineage_overrides": ov[ov.session_id.fillna("") != sid].reset_index(drop=True)})
    return {"discarded": sid, "kept_aside": len(keep)}


def _node_info(tables: dict[str, pd.DataFrame]) -> dict[str, tuple[str, str, str]]:
    """column node id -> (system, table label, column) from the collected tables (not the gated graph)."""
    out = {}
    for r in tables["oracle_columns"].itertuples():
        out[S.oracle_col(r.schema_name, r.table_name, r.column_name)] = (S.SOURCE, f"{r.schema_name}.{r.table_name}".upper(), r.column_name)
    for r in tables["uc_columns"].itertuples():
        out[S.uc_col(r.table_fqn, r.column_name)] = (P.HUB, r.table_fqn.lower(), r.column_name.lower())
    for r in tables["pbi_columns"].itertuples():
        if str(r.is_measure).lower() != "true":
            out[S.pbi_col(r.dataset_id, r.table_name, r.column_name)] = ("Power BI", f"{r.dataset_id}/{r.table_name}", r.column_name)
    for r in tables.get("bi_columns", pd.DataFrame(columns=S.TABLES["bi_columns"])).itertuples():
        out[S.bi_col(r.system, r.container, r.table_name, r.column_name)] = (r.system, f"{r.container}/{r.table_name}", r.column_name)
    return out


def _table_info(tables: dict[str, pd.DataFrame]) -> dict[str, tuple[str, str, list[dict]]]:
    """table node id -> (system, label, [{id, name, dtype}] columns) from the collected tables."""
    out: dict[str, tuple[str, str, list[dict]]] = {}

    def add(tid, system, label, col):
        out.setdefault(tid, (system, label, []))[2].append(col)
    for r in tables["oracle_columns"].itertuples():
        add(S.oracle_table(r.schema_name, r.table_name), S.SOURCE, f"{r.schema_name}.{r.table_name}".upper(),
            {"id": S.oracle_col(r.schema_name, r.table_name, r.column_name), "name": r.column_name, "dtype": SS._s(r.data_type)})
    uc = tables["uc_columns"]
    uc = uc.assign(_o=pd.to_numeric(uc.ordinal, errors="coerce")).sort_values(["table_fqn", "_o"], kind="stable")
    for r in uc.itertuples():
        add(S.uc_table(r.table_fqn), P.HUB, r.table_fqn.lower(),
            {"id": S.uc_col(r.table_fqn, r.column_name), "name": r.column_name.lower(), "dtype": SS._s(r.data_type)})
    ds_name = dict(zip(tables["pbi_dataset"].dataset_id, tables["pbi_dataset"].dataset_name))
    for r in tables["pbi_columns"].itertuples():
        if str(r.is_measure).lower() != "true":
            add(S.pbi_table(r.dataset_id, r.table_name), "Power BI", f"{ds_name.get(r.dataset_id, r.dataset_id)} / {r.table_name}",
                {"id": S.pbi_col(r.dataset_id, r.table_name, r.column_name), "name": r.column_name, "dtype": SS._s(r.data_type)})
    for r in tables.get("bi_columns", pd.DataFrame(columns=S.TABLES["bi_columns"])).itertuples():
        add(S.bi_table(r.system, r.container, r.table_name), r.system, f"{r.container} / {r.table_name}",
            {"id": S.bi_col(r.system, r.container, r.table_name, r.column_name), "name": r.column_name, "dtype": SS._s(r.data_type)})
    return out


def migrate(store, pairs_cfg: list[dict] | None = None) -> bool:
    """First start on the session flow. Earlier work is kept, nothing is regenerated (no LLM calls):
    the Databricks-internal lineage goes to lineage_internal; the first pair's draft (pair flow) or the
    earlier stitching result becomes the open version 1 session; drafts of later pairs are kept aside for
    the versions that add them; earlier manual edits belong to version 1."""
    pairs_cfg = pairs_cfg if pairs_cfg is not None else _pairs_cfg()
    tables = load_all(store)
    if in_session_flow(tables):
        return False
    cmap, pm = tables["lineage_column_map"], tables["lineage_pair_mappings"]
    if cmap.empty and pm.empty:
        return False
    internal = SS.internal_rows(cmap)
    groups = []
    c2t = SS.col_tables(_table_info(tables))
    sid = f"s1-{SS.now().replace(':', '').replace('-', '')[:15]}"
    for i, p in enumerate(pairs_cfg):
        rows = pm[pm.pair_id == p["id"]]
        if len(rows):
            sel = rows.selected.astype(str).str.lower() == "true"
            sub = rows.rename(columns={"suggested_status": "status"})
        else:
            sub = cmap[(cmap.source_system == p["source"]) & (cmap.tgt_system == p["target"])]
            sel = sub.status.isin(S.LIVE_STATUSES)
        if sub.empty:
            continue
        g = SS.suggestion_groups(sid if i == 0 else SS.PARKED, p["id"], sub.assign(group_id=""))
        ticks = {SS.group_id([a], [b]): bool(x) for a, b, x in zip(sub.source_node, sub.target_node, sel.values)}
        g["selected"] = [str(ticks.get(x, False)).lower() for x in g.group_id]
        g["origin"] = [SS.USER if m == "manual" else SS.SUGGESTED for m in g.method]
        groups.append(g)
        groups.append(SS.derive_table_groups(sid if i == 0 else SS.PARKED, p["id"], g, c2t, SS.SUGGESTED))
    ov = O.frame(tables["lineage_overrides"]).copy()
    ov["session_id"] = ov.session_id.fillna("").replace("", sid)
    session = pd.DataFrame([{"session_id": sid, "version": "1", "base_version": "", "pair_ids": SS.jl([pairs_cfg[0]["id"]]) if pairs_cfg else "[]",
                             "status": SS.DRAFT, "created_at": SS.now(), "saved_at": None, "saved_by": None,
                             "note": f"Adds {pairs_cfg[0]['label']} (kept from the earlier draft)" if pairs_cfg else "",
                             "tables_approved": "[]"}])
    rebuild(store, {"lineage_internal": internal, "lineage_sessions": session, "lineage_overrides": ov,
                    "lineage_mapping_groups": SS.concat(pd.DataFrame(columns=S.TABLES["lineage_mapping_groups"]), *groups)})
    return True


def upgrade_open_session(store) -> bool:
    """A version opened before mapping had a table level (tables_approved never set): the pairs it took from
    its base version keep an approved table mapping, worked out from their column mappings; a pair it adds gets
    its table mapping suggested the same way and waits for approval. Nothing is saved or approved for the user."""
    tables = load_all(store)
    sess = SS.open_session(tables["lineage_sessions"])
    if sess is None or SS._s(sess.get("tables_approved")):
        return False
    sid = sess["session_id"]
    base = []
    if SS._s(sess["base_version"]):
        base = SS.pl(SS.version_row(tables["lineage_versions"], int(float(sess["base_version"])))["pairs"])
    groups = tables["lineage_mapping_groups"]
    c2t = SS.col_tables(_table_info(tables))
    extra = []
    for pid in SS.pl(sess["pair_ids"]):
        mine = groups[(groups.session_id == sid) & (groups.pair_id == pid)]
        if SS.tables_only(mine).empty:
            extra.append(SS.derive_table_groups(sid, pid, SS.columns_only(mine), c2t, SS.BASE if pid in base else SS.SUGGESTED))
    store.write_many({"lineage_sessions": SS.update_session(tables["lineage_sessions"], sid, tables_approved=SS.jl(base)),
                      "lineage_mapping_groups": SS.concat(groups, *extra)})
    return True


def _counts(store) -> dict[str, int]:
    t = store.read_many(["lineage_column_map", "lineage_nodes", "lineage_edges", "lineage_versions"])
    return {"links": len(t["lineage_column_map"]), "nodes": len(t["lineage_nodes"]), "edges": len(t["lineage_edges"]),
            "versions": SS.latest_version(t["lineage_versions"])}


def apply_decision(store, map_id: str, accept: bool) -> None:
    cmap = store.read("lineage_column_map")
    cmap.loc[cmap.map_id == map_id, "status"] = S.ACCEPTED if accept else S.REJECTED
    q = store.read("lineage_review_queue")
    q.loc[q.map_id == map_id, "decision"] = "accepted" if accept else "rejected"
    rebuild(store, {"lineage_column_map": cmap, "lineage_review_queue": q})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--samples", action="store_true", help="enable sample-data matching")
    args = ap.parse_args()
    cfg = Config()
    if args.samples:
        cfg.sample_matching = True
    if args.demo:
        cfg.mode = "demo"
    store = make_store(cfg)
    print(stitch_and_graph(cfg, store, collect(cfg, store)))


if __name__ == "__main__":
    main()
