"""LineageService: the one object the API talks to. Holds config, store, cached graphs and the refresh job."""

from __future__ import annotations

import threading
from pathlib import Path
import time

import pandas as pd

from . import overrides as O
from . import pairs as P
from . import schema as S
from . import sessions as SS
from . import ui_config
from .config import Config
from .dashboard import compute
from .graph import to_networkx, trace
from .lineage_view import build_payload, default_focus, render_html
from . import pipeline as PL
from .pipeline import apply_decision, make_store, rebuild, refresh_metadata
from .store import CachedStore, MemoryStore

_WAREHOUSE_NAMES: dict[str, str] = {}  # SQL warehouse id -> name, looked up once

# tables the lineage_view payload reads for column types, view names, workspaces and pipelines
VIEW_TABLES = ("uc_columns", "oracle_columns", "pbi_columns", "uc_sql_objects", "pbi_reports", "ingestion_mapping")
COLUMN_TYPES = {"oracle_column", "uc_column", "pbi_column", "pbi_measure", "pbi_visual"}
CORE_TABLES = ("lineage_nodes", "lineage_edges", "lineage_column_map", "lineage_match_evidence",
               "lineage_sample_profile", "lineage_review_queue", "lineage_overrides", "lineage_sessions",
               "lineage_mapping_groups", "lineage_internal", "lineage_versions")
NAME_TABLES = ("oracle_columns", "uc_columns", "pbi_columns", "bi_columns")
TABLE_INFO_TABLES = ("oracle_columns", "uc_columns", "pbi_columns", "pbi_dataset", "bi_columns")


class LineageService:
    def __init__(self, cfg: Config | None = None, store=None, autoconnect: bool = True) -> None:
        self._lock = threading.RLock()
        self._cache: dict = {}
        self._fresh_at = 0.0
        self.ui = ui_config.load()
        self.last_run: dict | None = None
        self.job: dict = {"state": "idle", "step": "", "progress": 0.0, "started": None, "finished": None, "error": ""}
        self.loading = False
        self.live = "pending"  # Databricks metadata read live: pending | reading | ready | error
        self.store_error = ""
        self.cfg = cfg or Config()
        S.set_source(self.cfg.source_name)
        self.store = store
        if store is not None:
            self.connected = True
        else:
            self.connected = False
            if autoconnect:
                self.connect()

    # ---- connection -----------------------------------------------------------
    def connect(self) -> None:
        """(Re)read settings and open the store. A failure leaves an in-memory store so the Settings tab still works."""
        with self._lock:
            self.cfg = Config()
            S.set_source(self.cfg.source_name)
            self.ui = ui_config.load()
            self.store_error = ""
            try:
                self.store = make_store(self.cfg)
                self.connected = True
            except Exception as e:
                self.store, self.connected, self.store_error = CachedStore(MemoryStore()), False, str(e)
            self._cache.clear()
            self.last_run = None
            self.live = "pending"

    def reload_config(self) -> None:
        """Re-read settings that do not need a new Databricks connection (thresholds, LLM, sources)."""
        with self._lock:
            self.cfg = Config()
            S.set_source(self.cfg.source_name)
            self.ui = ui_config.load()

    def warm(self) -> None:
        """Startup load: demo data is built immediately, a Databricks store is read once in the background."""
        def go():
            self.loading = True
            try:
                if self.cfg.mode == "demo":
                    if not self.has_data():
                        self.refresh_sync()
                        self._invalidate()
                    self.live = "ready"
                elif self.connected:
                    # local copy first (instant); the warehouse may still be asleep
                    self.store.read_many(list(CORE_TABLES) + ["lineage_end_to_end"])
                    if PL.migrate(self.store, self.ui.get("pairs", [])):
                        self._invalidate()
                    if PL.upgrade_open_session(self.store):  # opened before the table level existed
                        self._invalidate()
                    self._tables()
            except Exception as e:  # shown in status; the UI stays usable
                self.store_error = str(e)
            finally:
                self.loading = False
            if self.cfg.mode != "demo" and self.connected and hasattr(self.store, "prepare"):
                self._background_sync()
                self._read_live()
        threading.Thread(target=go, daemon=True).start()

    def _read_live(self) -> None:
        """Databricks metadata is not copied: read it live from information_schema after every start."""
        # already read this run (an empty frame left by the startup load of the stored tables does not count)
        if self.store.cached("uc_columns") and len(self.store.read("uc_columns")):
            self.live = "ready"
            return
        self.live = "reading"
        try:
            PL.read_live(self.cfg, self.store)
            self.live = "ready"
            self._invalidate()
        except Exception as e:
            self.live = "error"
            hint = (" The identity of this connection needs SELECT on system.access.column_lineage and on the information_schema "
                    "of the catalog, and USE CATALOG / USE SCHEMA.") if any(w in str(e).lower() for w in ("permission", "privilege", "denied", "not authorized", "insufficient")) else ""
            self.store_error = f"Reading Unity Catalog metadata: {e}{hint}"

    def _background_sync(self) -> None:
        """Wake the warehouse, create missing tables, then pull anything changed in Databricks meanwhile."""
        store = self.store
        try:
            store.prepare()
            changed = store.sync([n for n in S.TABLES if store.cached(n)])
            if changed and store is self.store:
                self._invalidate()
            self.store_error = ""
        except Exception as e:
            self.store_error = f"Databricks sync: {e}"

    def need_connection(self) -> None:
        if not self.connected:
            raise ConnectionError(self.store_error or "Not connected")

    def has_data(self) -> bool:
        """Never waits on the warehouse: answers from memory or the local copy only."""
        if ("t", None) not in self._cache and not self.store.cached("lineage_nodes"):
            return False
        try:
            return len(self._tables()[0]) > 0
        except Exception:
            return False

    ready = has_data

    # ---- status ---------------------------------------------------------------
    def status(self) -> dict:
        c = self.cfg
        configured = {
            "databricks": bool(c.warehouse_id and __import__("os").environ.get("DATABRICKS_HOST")),
            "oracle": c.has_source, "powerbi": bool(c.pbi_client_id or (c.pbi_collector == "fabric" and c.pbi_workspaces)),
            "llm": c.llm_provider != "heuristic",
            "tableau": bool(c.tableau_server and c.tableau_pat_name or c.tableau_file),
            "other": bool(c.other_file or c.mstr_url),
        }
        has = self.has_data() if not self.loading else False
        if c.mode == "demo":
            conn = {"id": "demo", "name": "Demo data", "saved": True}
        else:
            from . import connections as CON

            cid = CON.active_id()
            conn = {"id": cid, "name": next((x["name"] for x in CON.list_all() if x["id"] == cid), ""), "saved": bool(cid)}
        return {"mode": c.mode, "connected": self.connected or c.mode == "demo", "store_error": self.store_error,
                "has_data": has, "loading": self.loading, "catalog": c.catalog, "schema": c.schema,
                "llm": c.llm_provider, "llm_model": c.llm_model, "auto_threshold": c.auto_threshold,
                "review_threshold": c.review_threshold, "sample_matching": c.sample_matching,
                "pbi_collector": c.pbi_collector, "configured": configured, "live": self.live, "connection": conn,
                "needs_setup": c.mode != "demo" and (not self.connected or not configured["databricks"]),
                "last_run": self.last_run or (self._counts() if has else None), "job": self.job,
                "sync": {"pending": getattr(self.store, "pending_writes", []), "error": getattr(self.store, "sync_error", "")}}

    info = status

    def _counts(self) -> dict:
        nodes, edges = self._tables()
        cmap = self.store.read("lineage_column_map")
        return {"links": len(cmap), "needs_review": len(self.review()), "nodes": len(nodes), "edges": len(edges),
                "versions": SS.latest_version(self.store.read("lineage_versions"))}

    # ---- data -----------------------------------------------------------------
    def _tables(self, version=None):
        """The graph of a scope (see scope()): None = every saved lineage together; a saved version (int);
        "lin:<id>" = the latest version of one lineage; "s:<session id>" = the preview of a draft."""
        key = ("t", version)
        with self._lock:
            if key not in self._cache:
                if version is None:
                    d = self.store.read_many(["lineage_nodes", "lineage_edges"])
                    self._cache[key] = (d["lineage_nodes"], d["lineage_edges"])
                elif isinstance(version, str) and version.startswith("s:"):
                    d = PL.load_all(self.store)
                    sess = SS.session_row(d["lineage_sessions"], version[2:])  # KeyError: no such draft
                    _, n, e = PL.compose(d, sess, self._pairs_cfg())
                    self._cache[key] = (n, e)
                else:
                    d = self.store.read_many(["lineage_versions", "lineage_saved_nodes", "lineage_saved_edges", "lineage_registry"])
                    if isinstance(version, str) and version.startswith("lin:"):
                        lid = version[4:]
                        known = SS.lineages(d["lineage_registry"], d["lineage_versions"], self._pairs_cfg())
                        v = SS.lineage_latest(d["lineage_versions"], lid) if lid in known and not known[lid]["deleted"] else 0
                        if not v:
                            raise KeyError(f"lineage {lid}")
                    else:
                        v = int(version)
                        SS.version_row(d["lineage_versions"], v)  # KeyError when there is no such version
                    self._cache[key] = PL.saved_graph(d, v)
            return self._cache[key]

    @staticmethod
    def scope(lineage: str | None = None, version: int | None = None, session: str | None = None):
        """The cache/graph key of what a request looks at."""
        if session:
            return f"s:{session}"
        if version:
            return int(version)
        if lineage:
            return f"lin:{lineage}"
        return None

    def _cmap(self, version: int | None = None) -> pd.DataFrame:
        if version is None:
            return self.store.read("lineage_column_map")
        return self._cached(("cmap", version), lambda: PL.cmap_from_graph(*self._tables(version)))

    def _invalidate(self) -> None:
        with self._lock:
            self._cache.clear()

    def _cached(self, key, build):
        with self._lock:
            if key not in self._cache:
                self._cache[key] = build()
            return self._cache[key]

    # ---- refresh job ----------------------------------------------------------
    def _progress(self, step: str, pct: float) -> None:
        self.job.update(step=step, progress=round(pct, 2))

    def refresh_sync(self, samples: bool | None = None) -> dict:
        self.job = {"state": "running", "step": "Starting", "progress": 0.02, "started": time.time(), "finished": None, "error": ""}
        try:
            if samples is not None:
                self.cfg.sample_matching = samples
            self.need_connection() if self.cfg.mode != "demo" else None
            PL.migrate(self.store, self.ui.get("pairs", []))
            self.last_run = refresh_metadata(self.cfg, self.store, self._progress)
            self.live = "ready"  # the refresh read Databricks' metadata live
            self._invalidate()
            self.job.update(state="done", step="Done", progress=1.0, finished=time.time())
        except Exception as e:
            self.job.update(state="error", error=str(e), finished=time.time())
        return self.job

    def start_refresh(self, reconnect: bool = True, samples: bool | None = None) -> dict:
        with self._lock:
            if self.job["state"] == "running":
                return self.job
            if reconnect:
                self.reload_config()  # Save in Settings already reconnects when the connection changed
            self.job = {"state": "running", "step": "Starting", "progress": 0.02, "started": time.time(), "finished": None, "error": ""}
        threading.Thread(target=self._run_job, args=(samples,), daemon=True).start()
        return self.job

    def _run_job(self, samples) -> None:
        self.refresh_sync(samples)

    def refresh(self, samples: bool | None = None) -> dict:  # blocking form, kept for scripts and tests
        self.refresh_sync(samples)
        if self.job["state"] == "error":
            raise RuntimeError(self.job["error"])
        return self.last_run or {}

    def decide(self, map_id: str, accept: bool) -> dict:
        sess = self._open_session()
        if sess is not None:  # session flow: map_id is a mapping group of the open version
            with self._lock:
                res = PL.decide_group(self.store, sess["session_id"], map_id, accept)
                self._invalidate()
            return {"map_id": map_id, **res, "status": S.ACCEPTED if accept else S.REJECTED}
        with self._lock:
            cmap = self.store.read("lineage_column_map")
            if map_id not in set(cmap.map_id):
                raise KeyError(map_id)
            apply_decision(self.store, map_id, accept)
            self._invalidate()
        return {"map_id": map_id, "status": S.ACCEPTED if accept else S.REJECTED}

    # ---- sessions: map -> preview -> save, one locked version per save ----------------
    def _pairs_cfg(self) -> list[dict]:
        return P.source_pairs(self.ui.get("pairs", []))

    def _open_session(self) -> dict | None:
        return SS.open_session(self.store.read("lineage_sessions"))

    def _session_flow(self) -> bool:
        return PL.in_session_flow(self.store.read_many(["lineage_sessions", "lineage_internal"]))

    def _names(self) -> dict[str, tuple[str, str, str]]:
        return PL._node_info(self.store.read_many(list(NAME_TABLES)))

    @staticmethod
    def _queue(groups: pd.DataFrame) -> pd.DataFrame:
        """Suggestions waiting for a person: needs-review ones, and suggestions left unticked, not yet decided."""
        sug = SS.columns_only(groups)
        sug = sug[sug.origin == SS.SUGGESTED]
        undecided = ~sug.suggested_status.isin([S.ACCEPTED, S.REJECTED])
        return sug[undecided & ((sug.suggested_status == S.REVIEW) | (sug.selected.astype(str) != "true"))]

    def _fresh(self) -> None:
        """Saved lineage is shared: other people can save meanwhile, so look again at Databricks (at most every 20 s)."""
        if self.cfg.mode == "demo" or not self.connected or time.time() - self._fresh_at < 20:
            return
        self._fresh_at = time.time()
        try:
            if PL._refresh_shared(self.store):
                self._invalidate()
        except Exception:  # the warehouse is busy or asleep: keep showing what is loaded
            pass

    def versions(self, lineage_id: str | None = None) -> list[dict]:
        self._fresh()
        d = self.store.read_many(["lineage_versions", "lineage_registry"])
        v = SS.frame(d["lineage_versions"], "lineage_versions")
        known = SS.lineages(d["lineage_registry"], v, self._pairs_cfg())
        out = []
        for lid in ([lineage_id] if lineage_id else list(known)):
            for r in SS.lineage_versions(v, lid).to_dict("records"):
                out.append({"version": int(float(r["version"])), "revision": int(float(r["revision"])), "lineage_id": lid,
                            "name": SS._s(r["lineage_name"]) or known.get(lid, {}).get("name", ""),
                            "session_id": r["session_id"],
                            "base_version": int(float(r["base_version"])) if SS._s(r["base_version"]) else None,
                            "pairs": [{"id": x, "label": SS.pair_names(r).get(x) or self._pair_label(x)} for x in SS.pl(r["pairs"])],
                            "saved_at": r["saved_at"], "saved_by": r["saved_by"] or "",
                            "groups": int(r["group_count"] or 0), "edges": int(r["edge_count"] or 0),
                            "snapshot_path": r["snapshot_path"] or ""})
        return sorted(out, key=lambda x: -x["version"])

    def _pair_label(self, pid: str) -> str:
        return next((p["label"] for p in self._pairs_cfg() if p["id"] == pid), pid)

    def _system_choices(self) -> tuple[list[dict], list[dict]]:
        """Source systems (feed Databricks) and target systems (fed by Databricks), and whether each is set up."""
        conf = self.status()["configured"]
        need = {S.SOURCE: "oracle", "Power BI": "powerbi", "Tableau": "tableau", self.cfg.other_name: "other"}
        ok = lambda x: self.cfg.mode == "demo" or conf.get(need.get(x, ""), True)  # noqa: E731
        hub = P.HUB
        src = [{"system": p["source"], "configured": ok(p["source"])} for p in self._pairs_cfg() if p["target"] == hub and p["source"] != hub]
        tgt = [{"system": p["target"], "configured": ok(p["target"])} for p in self._pairs_cfg() if p["source"] == hub and p["target"] != hub]
        return src, tgt

    def lineages(self) -> list[dict]:
        """The connection's lineages (not deleted), newest first, with their latest version."""
        self._fresh()
        d = self.store.read_many(["lineage_versions", "lineage_registry", "lineage_sessions"])
        known = SS.lineages(d["lineage_registry"], d["lineage_versions"], self._pairs_cfg())
        sess = SS.open_session(d["lineage_sessions"])
        draft = SS.lineage_of(sess.get("lineage_id")) if sess else None
        out = []
        for lid, x in known.items():
            if x["deleted"]:
                continue
            vs = SS.lineage_versions(d["lineage_versions"], lid)
            last = vs.iloc[-1].to_dict() if len(vs) else {}
            out.append({**x, "versions": len(vs), "latest_version": int(float(last["version"])) if last else None,
                        "revision": int(float(last["revision"])) if last else 0,
                        "saved_at": SS._s(last.get("saved_at")), "saved_by": SS._s(last.get("saved_by")),
                        "groups": int(float(last.get("group_count") or 0)), "edges": int(float(last.get("edge_count") or 0)),
                        "draft": draft == lid})
        if sess is not None and draft not in known:  # a new lineage, not saved yet
            src, tgt = SS._s(sess.get("source_system")), SS._s(sess.get("target_system"))
            if not src or not tgt:
                src, tgt = SS.ends(self._pairs_cfg(), SS.pl(sess["pair_ids"]))
            out.append({"lineage_id": draft, "name": SS._s(sess.get("lineage_name")) or SS.default_name(src, tgt), "source": src,
                        "target": tgt, "created_at": SS._s(sess.get("created_at")), "deleted": False,
                        "versions": 0, "latest_version": None, "revision": 0, "saved_at": "", "saved_by": "", "groups": 0,
                        "edges": 0, "draft": True})
        return sorted(out, key=lambda x: (x["saved_at"] or x["created_at"] or ""), reverse=True)

    def session(self) -> dict:
        """The draft being built (or None), the connection's lineages, and the systems a lineage can use."""
        d = self.store.read_many(["lineage_sessions", "lineage_mapping_groups", "lineage_versions", "lineage_saved_groups"])
        sess = SS.open_session(d["lineage_sessions"])
        sources, targets = self._system_choices()
        sg = d["lineage_saved_groups"]
        gone = []
        for x in self.lineages():
            if x["latest_version"]:
                gone += SS.drift(sg[sg.version.astype(str) == str(x["latest_version"])], self._names())
        if self.cfg.mode != "demo" and self.live != "ready":
            gone = []  # Unity Catalog metadata is still being read: nothing can be called missing yet
        keep = {x.lower() for x in self.cfg.uc_schemas}   # columns of schemas the connection is not set to read are out of scope, not missing
        gone = [n for n in gone if not (keep and n.startswith("uc:") and n[3:].split(".")[1:2] and n[3:].split(".")[1].lower() not in keep)]
        return {"session": self._session_doc(sess, d["lineage_mapping_groups"]) if sess else None,
                "lineages": self.lineages(), "latest_version": SS.latest_version(d["lineage_versions"]),
                "sources": sources, "targets": targets, "drift": sorted(set(gone)), "systems": self.system_details(),
                "thresholds": {"auto": self.cfg.auto_threshold, "review": self.cfg.review_threshold}}

    def _session_doc(self, sess: dict, groups: pd.DataFrame) -> dict:
        mine = groups[groups.session_id == sess["session_id"]]
        queue = self._queue(mine)
        base_pairs: set[str] = set()
        if SS._s(sess["base_version"]):
            vr = SS.version_row(self.store.read("lineage_versions"), int(float(sess["base_version"])))
            base_pairs = set(SS.pl(vr["pairs"]))
        pairs = []
        for pid in SS.pl(sess["pair_ids"]):
            p = next((x for x in self._pairs_cfg() if x["id"] == pid), {"id": pid, "label": pid, "source": "", "target": ""})
            pg = mine[mine.pair_id == pid]
            g, tg = SS.columns_only(pg), SS.tables_only(pg)
            custom = SS.pair_names(sess).get(pid, "")
            pairs.append({**p, "label": custom or p["label"], "default_label": p["label"], "name": custom, "from_base": pid in base_pairs, "groups": len(g),
                          "ticked": int((g.selected.astype(str) == "true").sum()),
                          "needs_review": int((queue.pair_id == pid).sum()),
                          "tables_approved": pid in SS.tables_approved(sess),
                          "table_groups": len(tg), "tables_ticked": int((tg.selected.astype(str) == "true").sum())})
        lid = SS.lineage_of(sess.get("lineage_id"))
        known = SS.lineages(self.store.read("lineage_registry"), self.store.read("lineage_versions"), self._pairs_cfg())
        src, tgt = SS._s(sess.get("source_system")), SS._s(sess.get("target_system"))
        if not src or not tgt:
            src, tgt = SS.ends(self._pairs_cfg(), SS.pl(sess["pair_ids"]))
        base_rev = 0
        if SS._s(sess["base_version"]):
            vs = SS.lineage_versions(self.store.read("lineage_versions"), lid)
            hit = vs[vs.version.astype(str) == str(int(float(sess["base_version"])))]
            base_rev = int(float(hit.revision.iloc[0])) if len(hit) else 0
        return {"session_id": sess["session_id"], "version": int(float(sess["version"])),
                "lineage_id": lid, "lineage_name": SS._s(sess.get("lineage_name")) or (known.get(lid) or {}).get("name") or SS.default_name(src, tgt),
                "source": src, "target": tgt, "is_new": lid not in known,
                "extends": lid in known and (SS.end_of(known[lid]["source"]), SS.end_of(known[lid]["target"])) != (SS.end_of(src), SS.end_of(tgt)),
                "base_revision": base_rev,
                "base_version": int(float(sess["base_version"])) if SS._s(sess["base_version"]) else None,
                "status": sess["status"], "note": sess["note"] or "", "created_at": sess["created_at"],
                "pairs": pairs, "review_count": len(queue)}

    def _sid_check(self, sid: str) -> dict:
        sess = SS.session_row(self.store.read("lineage_sessions"), sid)
        if sess["status"] == SS.SAVED:
            raise SS.Locked(f"Version {sess['version']} is saved and cannot be edited. Start a new version to change it.")
        return sess

    def session_map(self, sid: str, pid: str) -> dict:
        """The IntelliMap of one pair of a version, in two levels. tables: the table mapping (rows of source
        tables -> target tables) and whether it is approved. groups: once it is, one block per ticked table
        mapping with its columns, the column mapping groups placed in it, and the columns nothing maps yet."""
        sess = SS.session_row(self.store.read("lineage_sessions"), sid)
        if pid not in SS.pl(sess["pair_ids"]):
            raise KeyError(pid)
        p = SS.pair_of(self._pairs_cfg(), pid)
        tables = self.store.read_many(list(TABLE_INFO_TABLES) + ["lineage_mapping_groups"])
        tinfo = PL._table_info(tables)
        g = tables["lineage_mapping_groups"]
        g = g[(g.session_id == sid) & (g.pair_id == pid)]

        def row(r):
            return {"group_id": r.group_id, "sources": SS.pl(r.source_nodes), "targets": SS.pl(r.target_nodes),
                    "cardinality": r.cardinality, "transform": SS._s(r.transform), "method": SS._s(r.method),
                    "confidence": float(r.confidence or 0), "reason": SS._s(r.reason),
                    "suggested_status": SS._s(r.suggested_status), "selected": str(r.selected) == "true",
                    "origin": SS._s(r.origin)}
        tg = SS.tables_only(g)
        if len(tg):  # suggestions stored earlier may point at tables that are not read (any more): do not offer them
            tg = tg[[all(n in tinfo for n in SS.pl(a) + SS.pl(b)) for a, b in zip(tg.source_nodes, tg.target_nodes)]]
        approved = pid in SS.tables_approved(sess)
        def side(system):  # table names only; the full path goes in "full" (a tooltip)
            ts = sorted(((tid, v) for tid, v in tinfo.items() if v[0] == system), key=lambda kv: SS.short_label(kv[1][1]).lower())
            short = SS.display_names({tid: v[1] for tid, v in ts})
            return [{"id": tid, "name": short[tid], "full": v[1], "dtype": f"{len(v[2])} col"} for tid, v in ts]
        rows_all = [row(r) for r in SS.columns_only(g).itertuples()]
        placed: set[str] = set()
        out = []
        for tp in (SS.blocks(tg, tinfo) if approved else []):
            s_ids, t_ids = {c["id"] for c in tp["source"]["cols"]}, {c["id"] for c in tp["target"]["cols"]}
            rows = [r for r in rows_all if r["group_id"] not in placed
                    and (set(r["sources"]) & s_ids) and (set(r["targets"]) & t_ids)]
            placed |= {r["group_id"] for r in rows}
            used = {n for r in rows if r["selected"] for n in r["sources"] + r["targets"]}
            out.append({**tp, "rows": rows,
                        "unmapped_sources": [c["id"] for c in tp["source"]["cols"] if c["id"] not in used],
                        "unmapped_targets": [c["id"] for c in tp["target"]["cols"] if c["id"] not in used]})
        doc = self._session_doc(sess, tables["lineage_mapping_groups"])
        return {"session": doc, "pair": next(x for x in doc["pairs"] if x["id"] == pid),
                "tables": {"approved": approved, "rows": [row(r) for r in tg.itertuples()],
                           "sources": side(p["source"]), "targets": side(p["target"])},
                "groups": out, "orphans": [r for r in rows_all if r["group_id"] not in placed] if approved else [],
                "thresholds": {"auto": self.cfg.auto_threshold, "review": self.cfg.review_threshold}}

    def save_tables(self, sid: str, pid: str, rows: list[dict], approve: bool) -> dict:
        p = SS.pair_of(self._pairs_cfg(), pid)
        with self._lock:
            res = PL.save_tables(self.cfg, self.store, sid, p, rows, approve)
            self._invalidate()
        return res

    def reopen_tables(self, sid: str, pid: str) -> dict:
        SS.pair_of(self._pairs_cfg(), pid)
        with self._lock:
            res = PL.reopen_tables(self.store, sid, pid)
            self._invalidate()
        return res

    def start_session(self, lineage_id: str | None = None, name: str = "", source: str = "", target: str = "") -> dict:
        """Create a lineage (name, source, target) or edit a saved one (lineage_id): opens its draft at
        Map tables. Pairs with nothing kept from before get suggestions right away."""
        spec = {"lineage_id": lineage_id, "name": name, "source": source, "target": target} if lineage_id else {"name": name, "source": source, "target": target}
        with self._lock:
            row = PL.start_session(self.store, spec, self._pairs_cfg())
            self._invalidate()
        g = self.store.read("lineage_mapping_groups")
        sid = row["session_id"]
        todo = [pid for pid in SS.pl(row["pair_ids"]) if pid not in SS.pl(row["tables_approved"])]
        for pid in todo:
            if not g[(g.session_id == sid) & (g.pair_id == pid)].empty:  # kept from an earlier draft (no AI calls)
                with self._lock:
                    PL.suggest_tables(self.cfg, self.store, sid, SS.pair_of(self._pairs_cfg(), pid))
                    self._invalidate()
        fresh = [pid for pid in todo if g[(g.session_id == sid) & (g.pair_id == pid)].empty]
        if fresh:
            self.start_suggest(sid, fresh[0], then=fresh[1:])
        return self.session()

    def start_suggest(self, sid: str, pid: str, then: list[str] | None = None) -> dict:
        """Suggest mappings for one pair in the background (and then for the pairs in `then`, one after another)."""
        p = SS.pair_of(self._pairs_cfg(), pid)
        self._sid_check(sid)
        with self._lock:
            if self.job["state"] == "running":
                return self.job
            self.reload_config()
            self.job = {"state": "running", "step": f"Suggesting {p['label']}", "progress": 0.02, "started": time.time(),
                        "finished": None, "error": "", "kind": "suggest", "pair": pid, "session": sid}

        def run():
            try:
                self.need_connection() if self.cfg.mode != "demo" else None
                res = PL.suggest(self.cfg, self.store, sid, p, self._progress)
                self._invalidate()
                for nxt in then or []:
                    q = SS.pair_of(self._pairs_cfg(), nxt)
                    self.job.update(step=f"Suggesting {q['label']}", pair=nxt, progress=0.05)
                    PL.suggest(self.cfg, self.store, sid, q, self._progress)
                    self._invalidate()
                self.job.update(state="done", step="Done", progress=1.0, finished=time.time(), result=res)
            except Exception as e:
                self.job.update(state="error", error=str(e), finished=time.time())
        threading.Thread(target=run, daemon=True).start()
        return self.job

    def save_groups(self, sid: str, pid: str, rows: list[dict], approve: bool) -> dict:
        p = SS.pair_of(self._pairs_cfg(), pid)
        with self._lock:
            res = PL.save_groups(self.store, sid, p, rows, approve)
            self._invalidate()
        return res

    def set_pair_name(self, sid: str, pid: str, name: str) -> dict:
        with self._lock:
            self._sid_check(sid)
            res = PL.set_pair_name(self.store, sid, pid, name)
            self._invalidate()
        return res

    def set_step(self, sid: str, step: str) -> dict:
        with self._lock:
            res = PL.set_step(self.store, sid, step)
            self._invalidate()
        return res

    def _whoami(self) -> str:
        if self.cfg.mode == "demo":
            return "demo user"
        try:
            from databricks.sdk import WorkspaceClient

            return WorkspaceClient().current_user.me().user_name or ""
        except Exception:
            return ""

    def save_version(self, sid: str, name: str | None = None, as_new: bool = False) -> dict:
        user = self._whoami()
        with self._lock:
            res = PL.save_version(self.store, sid, user, name=name, as_new=as_new, catalog=self.cfg.catalog)
            self._invalidate()
        return res

    def delete_lineage(self, lid: str) -> dict:
        user = self._whoami()
        with self._lock:
            res = PL.delete_lineage(self.store, lid, user, self._pairs_cfg())
            self._invalidate()
        return res

    def discard(self, sid: str) -> dict:
        with self._lock:
            res = PL.discard_session(self.store, sid)
            self._invalidate()
        return res

    # ---- manual edits (Lineage Explorer) ---------------------------------------
    def _edit_session(self) -> str:
        """Edits belong to the preview of the version being built; saved versions are locked."""
        if not self._session_flow():
            return ""
        sess = self._open_session()
        if sess is None or sess["status"] != SS.PREVIEW:
            raise SS.Locked("Saved lineage cannot be edited. Edits are made in the preview of a new version.")
        return sess["session_id"]

    def overrides(self) -> list[dict]:
        ov = self.store.read("lineage_overrides")
        sess = self._open_session()
        return O.records(O.for_session(ov, sess["session_id"]) if sess else ov)

    def _edit(self, change) -> dict:
        """Run change(overrides_df, cmap_df) -> (overrides_df, cmap_df | None, result), save, rebuild the graph.
        Only the open session's edits are passed to `change`; other sessions' edits are kept as they are."""
        sid = self._edit_session()
        with self._lock:
            d = self.store.read_many(["lineage_overrides", "lineage_column_map"])
            allv = O.frame(d["lineage_overrides"])
            mine = allv.session_id.fillna("").astype(str) == sid
            ov, cmap, result = change(allv[mine].reset_index(drop=True), d["lineage_column_map"])
            ov = ov.copy()
            ov["session_id"] = sid
            ov = SS.concat(allv[~mine], ov).reindex(columns=S.TABLES["lineage_overrides"])
            rebuild(self.store, {"lineage_overrides": ov, **({"lineage_column_map": cmap} if cmap is not None else {})})
            self._invalidate()
        return result

    def _column(self, nid: str) -> dict:
        n = self._node_records().get(nid)
        if not n or n["node_type"] not in COLUMN_TYPES:
            raise KeyError(nid)
        return n

    def add_link(self, source: str, target: str, note: str = "") -> dict:
        self._edit_session()
        if source == target:
            raise ValueError("A column cannot feed itself.")
        self._column(source), self._column(target)

        def change(ov, cmap):
            gone = O.find(ov, O.REMOVE, source, target)
            if gone:  # re-adding a link that was removed: just restore it
                return self._restore(ov, cmap, gone) + ({"restored": True},)
            live = cmap[(cmap.source_node == source) & (cmap.target_node == target) & cmap.status.isin(S.LIVE_STATUSES)]
            edges = self._tables()[1]
            if not live.empty or not edges[(edges.source_node == source) & (edges.target_node == target)
                                           & edges.status.isin(S.LIVE_STATUSES)].empty:
                raise ValueError("These columns are already linked.")
            ov, row = O.upsert(ov, O.ADD, source=source, target=target, note=note.strip())
            return ov, None, row
        return self._edit(change)

    @staticmethod
    def _restore(ov, cmap, row):
        hit = (cmap.source_node == row["source_node"]) & (cmap.target_node == row["target_node"])
        cmap = cmap.copy()
        cmap.loc[hit, "status"] = row.get("value") or S.AUTO
        return O.drop(ov, row["override_id"]), cmap

    def remove_link(self, source: str, target: str) -> dict:
        def change(ov, cmap):
            added = O.find(ov, O.ADD, source, target)
            if added:  # a manual link: removing it just undoes the edit
                return O.drop(ov, added["override_id"]), None, {"undone": added["override_id"]}
            edges = self._tables()[1]
            if edges[(edges.source_node == source) & (edges.target_node == target)].empty:
                raise KeyError(f"{source} -> {target}")
            prev = cmap[(cmap.source_node == source) & (cmap.target_node == target)].status
            ov, row = O.upsert(ov, O.REMOVE, source=source, target=target,
                               value=str(prev.iloc[0]) if len(prev) else S.AUTO)
            return ov, None, row
        return self._edit(change)

    def rename(self, nid: str, name: str) -> dict:
        self._edit_session()
        n = self._column(nid)
        name = name.strip()

        def change(ov, cmap):
            old = O.find(ov, O.RENAME, nid)
            original = old["note"] if old else n["name"]
            if not name or name == original:  # empty, or back to the original: reset
                return (O.drop(ov, old["override_id"]) if old else ov), None, {"node_id": nid, "name": original, "reset": True}
            ov, row = O.upsert(ov, O.RENAME, node=nid, value=name, note=original)
            return ov, None, row
        return self._edit(change)

    def undo(self, oid: str) -> dict:
        def change(ov, cmap):
            hit = ov[ov.override_id == oid]
            if hit.empty:
                raise KeyError(oid)
            row = hit.iloc[0].to_dict()
            if row["kind"] == O.REMOVE:
                ov, cmap = self._restore(ov, cmap, row)
                return ov, cmap, {"undone": oid}
            return O.drop(ov, oid), None, {"undone": oid}
        return self._edit(change)

    # ---- views ----------------------------------------------------------------
    def effective_settings(self) -> dict[str, str]:
        """What each setting is actually using right now (saved value, environment, or built-in default)."""
        c = self.cfg
        return {"LINEAGEIQ_MODE": c.mode, "LINEAGEIQ_CATALOG": c.uc_catalogs[0] if c.uc_catalogs else c.catalog, "LINEAGEIQ_STORE_CATALOG": c.catalog, "LINEAGEIQ_SCHEMA": c.schema,
                "UC_CATALOGS": ",".join(c.uc_catalogs), "DATABRICKS_WAREHOUSE_ID": c.warehouse_id,
                "LLM_PROVIDER": c.llm_provider, "LLM_MODEL": c.llm_model, "AUTO_THRESHOLD": f"{c.auto_threshold:.2f}",
                "REVIEW_THRESHOLD": f"{c.review_threshold:.2f}", "SAMPLE_MATCHING": "on" if c.sample_matching else "off",
                "SAMPLE_ROWS": str(c.sample_rows), "PBI_COLLECTOR": c.pbi_collector}

    def config(self) -> dict:
        from .collectors.sqlsource import ENGINES, OTHER_SQL

        return {**self.ui, "levels": {"table": "Object (table) level", "column": "Column level"},
                "source_databases": [{"id": "oracle", "label": "Oracle"}] + [{"id": k, "label": v[0]} for k, v in ENGINES.items()]
                + [{"id": OTHER_SQL, "label": "Other SQL database (by URL)"}]}

    def dashboard(self, version: int | None = None) -> dict:
        def build():
            nodes, edges = self._tables(version)
            d = self.store.read_many(["lineage_match_evidence", "lineage_sample_profile"])
            return compute(nodes, edges, self._cmap(version), d["lineage_match_evidence"], d["lineage_sample_profile"])
        return self._cached(("dash", version), build)

    def mode(self, version=None) -> dict:
        """What the graph shows: a draft's preview (editable), one saved lineage or version (read-only), or
        every saved lineage together."""
        if not self._session_flow():
            return {"mode": "working", "version": None, "editable": True}
        if isinstance(version, str) and version.startswith("s:"):
            sess = SS.session_row(self.store.read("lineage_sessions"), version[2:])
            return {"mode": "preview", "version": int(float(sess["version"])), "editable": sess["status"] == SS.PREVIEW}
        if version is None:
            return {"mode": "all", "version": None, "editable": False}
        if isinstance(version, str) and version.startswith("lin:"):
            v = SS.lineage_latest(self.store.read("lineage_versions"), version[4:])
            return {"mode": "saved", "version": v or None, "editable": False}
        return {"mode": "saved", "version": int(version), "editable": False}

    def view(self, include_review: bool = False, version: int | None = None) -> dict:
        """Cards, column lists and links for the Unity Catalog-style graph."""
        def build():
            nodes, edges = self._tables(version)
            tables = self.store.read_many(list(VIEW_TABLES))
            p = build_payload(nodes, edges, tables, include_review)
            p["systems"] = {s["name"]: s["color"] for s in self.ui["systems"]}
            p["inferred"] = ui_config.inferred_methods(self.ui)
            m = self.mode(version)
            p["overrides"] = self.overrides() if m["editable"] else []
            p["editable"], p["mode"], p["version"] = m["editable"], m["mode"], m["version"]
            return p
        payload = self._cached(("view", include_review, version), build)
        return {"payload": payload, "default_focus": default_focus(payload)}

    def view_html(self, focus: str | None, hops: int, include_review: bool, version: int | None = None) -> str:
        v = self.view(include_review, version)
        if focus in (None, ""):
            focus = v["default_focus"]
        elif focus == "all":
            focus = None
        return render_html(v["payload"], focus, hops)

    def _node_records(self, version: int | None = None) -> dict:
        return self._cached(("nodemeta", version), lambda: {r["node_id"]: r for r in self._tables(version)[0].to_dict("records")})

    def search(self, q: str = "", level: str | None = None, system: str | None = None, limit: int = 50,
               version: int | None = None) -> list[dict]:
        nodes = self._tables(version)[0]
        if level:
            nodes = nodes[nodes.node_type.str.endswith("column") | nodes.node_type.isin(["pbi_measure", "pbi_visual"])] \
                if level == "column" else nodes[nodes.node_type.isin(["oracle_table", "uc_table", "pbi_table", "pbi_dataset", "pbi_report"])]
        if system:
            nodes = nodes[nodes.system == system]
        if q:
            ql = q.lower()
            nodes = nodes[nodes.name.str.lower().str.contains(ql, regex=False) | nodes.node_id.str.lower().str.contains(ql, regex=False)]
        meta = self._node_records(version)
        out = []
        for r in nodes.head(limit).to_dict("records"):
            par = meta.get(r.get("parent_id") or "")
            out.append({"node_id": r["node_id"], "name": r["name"], "node_type": r["node_type"], "system": r["system"],
                        "parent_id": r.get("parent_id") or "", "parent_name": par["name"] if par else ""})
        return out

    def node(self, node_id: str, version: int | None = None) -> dict | None:
        meta = self._node_records(version)
        n = meta.get(node_id)
        if n is None:
            return None
        edges = self._tables(version)[1]
        live = edges[edges.status.isin(S.LIVE_STATUSES)]

        def edge_rows(df, other):
            return [{"node_id": r[other], "name": (meta.get(r[other]) or {}).get("name", r[other]),
                     "relationship": r["relationship"], "method": r["method"], "confidence": float(r["confidence"] or 0),
                     "status": r["status"], "level": r["level"]} for r in df.to_dict("records")]
        return {**n, "parent": meta.get(n.get("parent_id") or ""),
                "upstream": edge_rows(live[live.target_node == node_id], "source_node"),
                "downstream": edge_rows(live[live.source_node == node_id], "target_node")}

    def node_options(self, level: str, q: str = "", version: int | None = None) -> list[dict]:
        nodes, edges = self._tables(version)
        g = to_networkx(nodes, edges, level)
        parent = dict(zip(nodes.node_id, nodes.name))
        order = ui_config.system_order(self.ui)
        out = []
        for n, d in g.nodes(data=True):
            if g.degree(n) == 0:
                continue
            ctx = parent.get(d.get("parent_id") or "", "")
            label = f"{ctx}.{d['name']}" if ctx else d["name"]
            if q and q.lower() not in label.lower():
                continue
            out.append({"id": n, "label": label, "system": d["system"], "type": d["node_type"],
                        "node_id": n, "name": d["name"], "node_type": d["node_type"]})
        return sorted(out, key=lambda o: (order.get(o["system"], 9), o["label"].lower()))

    def trace(self, start: str, level: str, direction: str, include_review: bool = False,
              version: int | None = None) -> dict:
        """A trace as table cards: one card per table/report, with the traced columns as its rows."""
        nodes, edges = self._tables(version)
        g = to_networkx(nodes, edges, level, include_review)
        if start not in g:
            raise KeyError(start)
        sub = trace(g, start, direction)
        meta = self._node_records(version)
        cards: dict[str, dict] = {}

        def card_of(nid: str) -> str:
            d = meta[nid]
            return d["parent_id"] if level == "column" and d.get("parent_id") else nid

        for nid in sub.nodes:
            cid = card_of(nid)
            c = meta.get(cid, meta[nid])
            card = cards.setdefault(cid, {"id": cid, "name": c["name"], "system": c["system"], "type": c["node_type"], "rows": []})
            if level == "column" and cid != nid:
                card["rows"].append({"id": nid, "name": meta[nid]["name"], "type": meta[nid]["node_type"]})
        out_edges = [{"source": a, "target": b, "source_card": card_of(a), "target_card": card_of(b),
                      "method": d["method"], "confidence": float(d["confidence"]), "status": d["status"],
                      "reason": d.get("reason", ""), "relationship": d["relationship"]} for a, b, d in sub.edges(data=True)]
        for c in cards.values():
            c["rows"].sort(key=lambda r: r["name"].lower())
        nodes_out = [{"node_id": n, **{k: meta[n][k] for k in ("node_type", "system", "name")}} for n in sub.nodes if n in meta]
        return {"start": start, "level": level, "cards": list(cards.values()), "edges": out_edges, "nodes": nodes_out}

    def impact(self, node_id: str, version: int | None = None) -> dict:
        """Everything downstream of a node, with the Power BI visuals and measures it reaches."""
        nodes, edges = self._tables(version)
        level = "table" if node_id in set(nodes[nodes.node_type.isin(["oracle_table", "uc_table", "pbi_table"])].node_id) else "column"
        t = self.trace(node_id, level, "downstream", version=version)
        types = set(self.ui["impact_node_types"])
        affected = [n for n in t["nodes"] if n["node_type"] in types and n["node_id"] != node_id]
        return {"node": node_id, "level": level, "affected": affected, "trace": t,
                "counts": {"affected": len(affected), "visuals": sum(a["node_type"] == "pbi_visual" for a in affected),
                           "measures_columns": sum(a["node_type"] in ("pbi_measure", "pbi_column") for a in affected)}}

    def overview(self, level: str, include_review: bool = False, version: int | None = None) -> dict:
        """The whole lineage as cards, in the trace shape: one card per table ("table"), or one per system with the
        number of table links between systems ("system")."""
        nodes, edges = self._tables(version)
        g = to_networkx(nodes, edges, "table", include_review)
        g.remove_nodes_from([n for n in list(g.nodes) if g.degree(n) == 0])
        meta = self._node_records(version)
        if level == "table":
            cards = [{"id": n, "name": meta[n]["name"], "system": meta[n]["system"], "type": meta[n]["node_type"], "rows": []}
                     for n in g.nodes if n in meta]
            out = [{"source": a, "target": b, "source_card": a, "target_card": b, "method": d["method"],
                    "confidence": float(d["confidence"]), "status": d["status"], "reason": d.get("reason", ""),
                    "relationship": d["relationship"]} for a, b, d in g.edges(data=True)]
            return {"start": "", "level": "table", "cards": cards, "edges": out}
        detail = self.system_details()
        tables: dict[str, int] = {}
        for n in g.nodes:
            s = meta.get(n, {}).get("system", "")
            tables[s] = tables.get(s, 0) + 1
        flows: dict[tuple[str, str], int] = {}
        for a, b in g.edges:
            sa, sb = meta.get(a, {}).get("system", ""), meta.get(b, {}).get("system", "")
            if sa != sb:
                flows[(sa, sb)] = flows.get((sa, sb), 0) + 1
        cards = [{"id": f"sys:{s}", "name": s, "system": s, "type": "system", "detail": detail.get(s, ""),
                  "rows": [], "tables": n} for s, n in tables.items()]
        out = [{"source": f"sys:{a}", "target": f"sys:{b}", "source_card": f"sys:{a}", "target_card": f"sys:{b}",
                "method": "", "confidence": 1.0, "status": "", "reason": "", "relationship": "",
                "label": f"{n} table link{'s' if n != 1 else ''}"} for (a, b), n in flows.items()]
        return {"start": "", "level": "table", "cards": cards, "edges": out}

    def system_details(self) -> dict[str, str]:
        """A readable name for each connected system: Oracle service and schemas, Databricks SQL warehouse and
        catalog, Power BI workspaces, Tableau site, the other tool's file."""
        def build() -> dict[str, str]:
            c = self.cfg
            out: dict[str, str] = {}
            if c.mode == "demo":
                return {"Oracle": "demo · ERP", "Databricks": f"demo warehouse · {c.catalog}", "Power BI": "demo workspace",
                        "Tableau": "demo site"}
            if c.has_source and not c.oracle_dsn:
                out[c.source_name] = (c.srcdb_database or c.srcdb_host or "database") + (f" · {', '.join(c.srcdb_schemas)}" if c.srcdb_schemas else "")
            if c.oracle_dsn:
                svc_name = c.oracle_dsn.rsplit("/", 1)[-1] or c.oracle_dsn
                out["Oracle"] = f"{svc_name} · {', '.join(c.oracle_schemas)}" if c.oracle_schemas else svc_name
            if c.warehouse_id:
                if c.warehouse_id not in _WAREHOUSE_NAMES:
                    try:
                        from databricks.sdk import WorkspaceClient

                        _WAREHOUSE_NAMES[c.warehouse_id] = WorkspaceClient().warehouses.get(c.warehouse_id).name or c.warehouse_id
                    except Exception:
                        _WAREHOUSE_NAMES[c.warehouse_id] = c.warehouse_id
                wh = _WAREHOUSE_NAMES[c.warehouse_id]
                out["Databricks"] = f"{wh} · {c.catalog}"
            try:
                rep = self.store.read("pbi_reports")
                names = sorted({str(x) for x in rep.get("workspace_name", []) if str(x) and str(x) != "nan"})
                if names:
                    out["Power BI"] = ", ".join(names)
            except Exception:
                pass
            if c.tableau_server or c.tableau_file:
                out["Tableau"] = c.tableau_site or c.tableau_server.split("//")[-1].split("/")[0] or Path(c.tableau_file).name
            if c.other_collector == "microstrategy" and c.mstr_url:
                out[c.other_name] = c.mstr_url.split("//")[-1].split("/")[0]
            elif c.other_file:
                out[c.other_name] = Path(c.other_file).name
            return out
        return self._cached(("sysdetail",), build)

    def edges_list(self, level: str, version: int | None = None) -> list[dict]:
        nodes, edges = self._tables(version)
        name = dict(zip(nodes.node_id, nodes.name))
        sysm = dict(zip(nodes.node_id, nodes.system))
        e = edges[(edges.level == level) & edges.status.isin(S.LIVE_STATUSES)]
        return [{"source": r.source_node, "source_name": name.get(r.source_node), "source_system": sysm.get(r.source_node),
                 "target": r.target_node, "target_name": name.get(r.target_node), "target_system": sysm.get(r.target_node),
                 "relationship": r.relationship, "method": r.method, "confidence": float(r.confidence), "status": r.status}
                for r in e.itertuples()]

    def review(self, include_decided: bool = False) -> list[dict]:
        """Session flow: the open version's suggestions waiting for a decision (accepting one ticks its mapping
        group, rejecting unticks it). Before the session flow: the stitcher's needs-review links."""
        if self._session_flow():
            sess = self._open_session()
            if sess is None:
                return []
            g = self.store.read("lineage_mapping_groups")
            g = SS.columns_only(g[g.session_id == sess["session_id"]])
            pend = g[g.origin == SS.SUGGESTED] if include_decided else self._queue(g)
            names = self._names()
            sysof = {p["id"]: (p["source"], p["target"]) for p in self._pairs_cfg()}

            def label(ids):
                return ", ".join(f"{names[n][1]}.{names[n][2]}" if n in names else n for n in ids)
            out = []
            for r in pend.sort_values("confidence", ascending=False).itertuples():
                srcs, tgts = SS.pl(r.source_nodes), SS.pl(r.target_nodes)
                st = r.suggested_status if r.suggested_status in (S.ACCEPTED, S.REJECTED) else S.REVIEW
                out.append({"map_id": r.group_id, "status": st, "source_system": sysof.get(r.pair_id, ("", ""))[0],
                            "source": label(srcs), "target_system": sysof.get(r.pair_id, ("", ""))[1],
                            "target": label(tgts), "method": r.method, "confidence": float(r.confidence or 0),
                            "reason": SS._s(r.reason), "cardinality": r.cardinality, "pair_id": r.pair_id,
                            "selected": str(r.selected) == "true", "version": int(float(sess["version"])),
                            "evidence": None})
            return out
        d = self.store.read_many(["lineage_column_map", "lineage_match_evidence"])
        cmap = d["lineage_column_map"]
        ev = {r["map_id"]: r for r in d["lineage_match_evidence"].to_dict("records")}
        pend = cmap if include_decided else cmap[cmap.status == S.REVIEW]
        out = []
        for r in pend.sort_values("confidence", ascending=False).itertuples():
            e = ev.get(r.map_id)
            out.append({"map_id": r.map_id, "status": r.status, "source_system": r.source_system,
                        "source": f"{r.source_table}.{r.source_column}", "target_system": r.tgt_system,
                        "target": f"{r.tgt_table}.{r.tgt_column}", "method": r.method,
                        "confidence": float(r.confidence), "reason": r.reason,
                        "evidence": None if not e else {k: (float(e[k]) if k != "effect" else e[k]) for k in
                                                        ("value_overlap", "distinct_similarity", "pattern_match", "effect")}})
        return out

    review_queue = review

    def links(self, version: int | None = None) -> list[dict]:
        """Every stitched column link (the old dashboard's 'All stitched column links' table)."""
        cmap = self._cmap(version)
        cols = ["source_system", "source_table", "source_column", "tgt_system", "tgt_table", "tgt_column", "method", "confidence", "status", "reason"]
        return [{k: (None if pd.isna(v) else v) for k, v in r.items()} for r in cmap[cols].to_dict("records")]

    def exports(self, level: str, fmt: str, start: str | None, direction: str, include_review: bool = False,
                version: int | None = None):
        from .exporters import export_lineage

        nodes, edges = self._tables(version)
        return export_lineage(nodes, edges, level, fmt, self.cfg, start, direction)
