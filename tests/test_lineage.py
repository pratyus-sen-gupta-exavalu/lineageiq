import base64
import json

import pandas as pd

from lineageiq import schema as S
from lineageiq.collectors.powerbi import parse_pbir_parts, parse_scan_result, parse_source_table
from lineageiq.demo_data import DS, REP, demo_tables
from lineageiq.export import openlineage_events, property_graph_json
from lineageiq.graph import build_graph, to_dot, to_networkx, trace
from lineageiq.llm.heuristic import HeuristicLLM
from lineageiq.pipeline import apply_decision, collect, stitch_and_graph
from lineageiq.config import Config
from lineageiq.stitch import stitch
from lineageiq.stitch.names import rule_score
from lineageiq.stitch.sqlcols import parse_select_lineage
from lineageiq.store import MemoryStore


def run_demo():
    cfg = Config(mode="demo")
    store = MemoryStore()
    collect(cfg, store)
    stitch_and_graph(cfg, store)
    return cfg, store


def test_rule_scores():
    assert rule_score("ORDER_ID", "order_id")[0] == 1.0
    assert rule_score("CustomerSegment", "customer_segment")[0] == 0.98
    assert rule_score("CUST_ID", "customer_id")[0] == 0.95
    assert rule_score("CLIENT_TYPE", "customer_category") is None
    assert rule_score("order_id", "order_id", "NUMBER", "string")[0] < 0.7


def test_sql_parse_alias_and_expression():
    rows = parse_select_lineage(
        "SELECT c.customer_id, upper(c.customer_name) AS customer_name, c.customer_class AS segment FROM main.silver.customers c")
    assert ("segment", "main.silver.customers", "customer_class") in rows
    assert ("customer_name", "main.silver.customers", "customer_name") in rows


def test_stitch_demo_methods():
    tables = demo_tables()
    cmap, queue = stitch(tables, HeuristicLLM())
    by = {(r.source_column, r.tgt_column): r for r in cmap.itertuples()}
    assert by[("ORDER_AMT", "order_amt")].method == "exact"          # Oracle -> Bronze
    assert by[("customer_class", "customer_segment")].method == "sql-parse"  # UC missed this
    assert by[("CLIENT_TYPE", "customer_category")].method == "ai"
    assert by[("CLIENT_TYPE", "customer_category")].status == S.REVIEW
    assert len(queue) == 1


def test_end_to_end_trace_visual_to_oracle():
    cfg, store = run_demo()
    # ai link is unreviewed: not on the live path yet
    apply_decision(store, S.map_id("ORACLE:ERP.CUSTOMERS.CLIENT_TYPE", "uc:main.bronze.customers.customer_category"), True)
    nodes, edges = store.read("lineage_nodes"), store.read("lineage_edges")
    g = to_networkx(nodes, edges, "column")
    v2 = S.pbi_visual(REP, "v2")
    up = trace(g, v2, "upstream")
    ids = set(up.nodes)
    assert S.oracle_col("ERP", "ORDERS", "ORDER_AMT") in ids
    assert S.oracle_col("ERP", "CUSTOMERS", "CLIENT_TYPE") in ids
    assert S.pbi_col(DS, "FactSales", "Total Revenue") in ids
    assert "digraph" in to_dot(up, v2)


def test_review_rejected_stays_rejected_on_rerun():
    cfg, store = run_demo()
    mid = S.map_id("ORACLE:ERP.CUSTOMERS.CLIENT_TYPE", "uc:main.bronze.customers.customer_category")
    apply_decision(store, mid, False)
    stitch_and_graph(cfg, store)
    cmap = store.read("lineage_column_map")
    assert cmap[cmap.map_id == mid].status.iloc[0] == S.REJECTED
    assert len(store.read("lineage_review_queue")) == 0


def test_table_level_and_impact():
    cfg, store = run_demo()
    g = to_networkx(store.read("lineage_nodes"), store.read("lineage_edges"), "table")
    down = trace(g, S.oracle_table("ERP", "ORDERS"), "downstream")
    assert S.pbi_report(REP) in down.nodes


def test_exports():
    cfg, store = run_demo()
    n, e = store.read("lineage_nodes"), store.read("lineage_edges")
    assert json.loads(property_graph_json(n, e))["edges"]
    ev = openlineage_events(n, e)
    assert ev and all(x["eventType"] == "COMPLETE" for x in ev)


def test_powerbi_parsers():
    m = 'let Source = Databricks.Catalogs("h","p",null), c = Source{[Name="main",Kind="Database"]}[Data], s = c{[Name="gold",Kind="Schema"]}[Data], t = s{[Name="fact_sales",Kind="Table"]}[Data] in t'
    assert parse_source_table(m) == "main.gold.fact_sales"
    assert parse_source_table("select * from Main.gold.dim_customer") == "main.gold.dim_customer"
    scan = {"workspaces": [{"id": "w", "name": "Sales", "datasets": [{"id": "d", "name": "M", "tables": [
        {"name": "T", "source": [{"expression": m}], "columns": [{"name": "A", "dataType": "Int64"}],
         "measures": [{"name": "Tot", "expression": "SUM(T[A])"}]}]}],
        "reports": [{"id": "r", "name": "R", "datasetId": "d"}]}]}
    out = parse_scan_result(scan)
    assert out["pbi_tables"].source_table.iloc[0] == "main.gold.fact_sales"
    assert out["pbi_columns"].is_measure.tolist() == ["false", "true"]

    def part(path, doc):
        return {"path": path, "payload": base64.b64encode(json.dumps(doc).encode()).decode()}

    parts = [
        part("definition/pages/p1/page.json", {"displayName": "Overview"}),
        part("definition/pages/p1/visuals/v1/visual.json", {"visual": {"visualType": "card", "query": {"queryState": {
            "Values": {"projections": [{"field": {"Measure": {"Expression": {"SourceRef": {"Entity": "T"}}, "Property": "Tot"}}}]}}}}}),
    ]
    assert parse_pbir_parts("r", parts) == [("r", "Overview", "v1", "card", "T", "Tot")]


def test_sourceiq_sheets_mapping_and_graph():
    from lineageiq.collectors.sourceiq import sheets_to_pbi_tables

    sheets = {
        "datasets": [{"Dataset ID": "d1", "Dataset Name": "Sales Model", "Workspace ID": "w1"}],
        "reports": [{"Workspace ID": "w1", "Workspace": "Sales", "Report ID": "r1", "Report Name": "Exec", "Dataset ID": "d1"}],
        "dataset_tables": [{"Dataset ID": "d1", "Table Name": "FactSales"}, {"Dataset ID": "d1", "Table Name": "Notes"}],
        "table_sources": [
            {"Dataset ID": "d1", "Table Name": "FactSales", "Source Type": "Databricks.Catalogs",
             "Database": "main", "Schema": "gold", "Object": "fact_sales"},
            {"Dataset ID": "d1", "Table Name": "Notes", "Source Type": "Excel.Workbook", "Object": "Notes"},
        ],
        "dataset_columns": [{"Dataset ID": "d1", "Table Name": "FactSales", "Column Name": "Revenue", "Data Type": "Decimal",
                             "Source Column": "revenue", "Expression": None}],
        "dataset_measures": [{"Dataset ID": "d1", "Table Name": "FactSales", "Measure Name": "Total Revenue",
                              "Expression": "SUM(FactSales[Revenue])"}],
        "report_pages": [{"Report ID": "r1", "Page Name": "p1", "Display Name": "Overview"}],
        "visuals": [{"Report ID": "r1", "Page Name": "p1", "Visual ID": "v1", "Title": "Revenue KPI", "Visual Type": "card"}],
        "field_usage": [{"Report ID": "r1", "Page Name": "p1", "Visual ID": "v1", "Field Kind": "Measure",
                         "Table Name": "FactSales", "Field Name": "Total Revenue"}] * 2,
    }
    out = sheets_to_pbi_tables(sheets)
    assert out["pbi_tables"].source_table.iloc[0] == "main.gold.fact_sales" and pd.isna(out["pbi_tables"].source_table.iloc[1])
    assert out["pbi_columns"].is_measure.tolist() == ["false", "true"]
    assert out["pbi_visual_columns"].values.tolist() == [["r1", "Overview", "v1", "Revenue KPI", "FactSales", "Total Revenue"]]
    # the mapped tables feed the normal pipeline: declared Source Column links Revenue to the Gold column
    t = demo_tables()
    for k, v in out.items():
        t[k] = v
    cmap, _ = stitch(t, None)
    row = cmap[(cmap.tgt_system == "Power BI") & (cmap.tgt_column == "Revenue")]
    assert row.method.tolist() == ["exact"] and row.source_column.tolist() == ["revenue"]


def test_sourceiq_extractor_importable_without_touching_it(tmp_path):
    """Stub a minimal Source IQ tree to prove the loader works despite our own app.py."""
    import sys

    from lineageiq.collectors.sourceiq import SourceIQPowerBICollector

    svc = tmp_path / "application" / "backend" / "app" / "services"
    svc.mkdir(parents=True)
    (svc / "powerbi_report_definition.py").write_text("X = 1\n")
    (svc / "powerbi_extractor.py").write_text(
        "from app.services.powerbi_report_definition import X\n"
        "def extract_workspace_metadata(*a, **k): return {}\n")
    cfg = Config(mode="demo")
    cfg.sourceiq_path = str(tmp_path)
    px = SourceIQPowerBICollector(cfg)._import()
    assert px.X if hasattr(px, "X") else True
    assert callable(px.extract_workspace_metadata)
    assert "app" not in sys.modules or not hasattr(sys.modules["app"], "services")
    assert not list(tmp_path.rglob("__pycache__"))


# ---- sample-data matching --------------------------------------------------

def _demo_with_samples(samples=True):
    cfg = Config(mode="demo")
    cfg.sample_matching = samples
    store = MemoryStore()
    collect(cfg, store)
    stitch_and_graph(cfg, store)
    return store


def test_profile_has_no_raw_values_and_compares():
    from lineageiq.stitch.profile import compare_profiles, profile_values

    a = profile_values(pd.Series([f"NA-{i % 5}" for i in range(50)]))
    b = profile_values(pd.Series([f"na-{i % 5}" for i in range(50)]))
    assert "NA-1" not in json.dumps(a)
    score, m = compare_profiles(a, b)
    assert m["value_overlap"] == 1.0 and score >= 0.7
    assert compare_profiles(profile_values(pd.Series(range(5))), b) is None  # too few rows


def test_sample_data_links_unnamed_columns_and_corroborates():
    store = _demo_with_samples()
    m = store.read("lineage_column_map")
    data = m[m.method == "data"].iloc[0]
    assert (data.source_column, data.tgt_column, data.status) == ("REGION_CD", "zone", S.REVIEW)
    ai = m[m.method == "ai"].iloc[0]
    assert ai.status == S.AUTO and "data corroborates" in ai.reason
    assert (store.read("lineage_match_evidence").effect == "data-only").sum() == 1


def test_sample_matching_off_changes_nothing():
    m = _demo_with_samples(False).read("lineage_column_map")
    assert "data" not in set(m.method) and (m[m.method == "ai"].status == S.REVIEW).all()


def test_sensitive_columns_not_profiled():
    from lineageiq.sampling import FrameSampler, profile_estate

    t = demo_tables()
    t["oracle_columns"].loc[len(t["oracle_columns"])] = ("ERP", "CUSTOMERS", "SSN_NO", "VARCHAR2", "Y")
    s = FrameSampler({("oracle", "ERP.CUSTOMERS"): pd.DataFrame({"SSN_NO": ["x"] * 30, "CUST_ID": range(30)})})
    prof = profile_estate(t, s)
    assert "SSN_NO" not in set(prof.column_name) and "CUST_ID" in set(prof.column_name)


# ---- exporters, API, end-to-end view ---------------------------------------

def _demo_tables_ready(samples=False):
    store = _demo_with_samples(samples)
    return Config(mode="demo"), store, store.read("lineage_nodes"), store.read("lineage_edges")


def test_export_level_filters_and_formats():
    import io
    import zipfile

    from lineageiq.exporters import export_lineage

    cfg, store, n, e = _demo_tables_ready()
    tbl = json.loads(export_lineage(n, e, "table", "json", cfg).data)
    col = json.loads(export_lineage(n, e, "column", "json", cfg).data)
    assert tbl["level"] == "table" and {x["level"] for x in tbl["edges"]} == {"table"}
    assert {x["level"] for x in col["edges"]} == {"column"} and len(col["edges"]) > len(tbl["edges"])

    pdf = export_lineage(n, e, "column", "pdf", cfg)
    assert pdf.data[:4] == b"%PDF" and pdf.mime == "application/pdf"

    pv = json.loads(export_lineage(n, e, "column", "purview", cfg).data)
    proc = next(p for p in pv["entities"] if p["attributes"]["name"] == "ERP.ORDERS -> main.bronze.orders")
    mapping = json.loads(proc["attributes"]["columnMapping"])[0]["ColumnMapping"]
    assert {"Source": "ORDER_AMT", "Sink": "order_amt"} in mapping
    assert proc["attributes"]["inputs"][0]["typeName"] == "oracle_table"
    pv_t = json.loads(export_lineage(n, e, "table", "purview", cfg).data)
    assert all("columnMapping" not in p["attributes"] for p in pv_t["entities"])

    z = zipfile.ZipFile(io.BytesIO(export_lineage(n, e, "column", "collibra", cfg).data))
    assert z.read("__CUSTOM-LINEAGE__/metadata.json")
    lin = json.loads(z.read("__CUSTOM-LINEAGE__/lineage.json"))
    assert lin[0]["src"]["leaf"]["type"] == "Column" and lin[0]["src"]["parent"]["type"] == "Table"
    lin_t = json.loads(zipfile.ZipFile(io.BytesIO(export_lineage(n, e, "table", "collibra", cfg).data)).read("__CUSTOM-LINEAGE__/lineage.json"))
    assert lin_t[0]["src"]["leaf"]["type"] == "Table" and "parent" not in lin_t[0]["src"]


def test_export_scope_limits_to_trace_and_purview_templates_are_configurable():
    from lineageiq.exporters import export_lineage

    cfg, store, n, e = _demo_tables_ready()
    start = S.oracle_col("ERP", "ORDERS", "ORDER_AMT")
    sub = json.loads(export_lineage(n, e, "column", "json", cfg, start, "downstream").data)
    assert 0 < len(sub["edges"]) < len(json.loads(export_lineage(n, e, "column", "json", cfg).data)["edges"])
    cfg.export_config = {"purview": {"oracle": {"host": "prod-ora", "service": "ERP1"}}}
    pv = export_lineage(n, e, "table", "purview", cfg).data.decode()
    assert "oracle://prod-ora/ERP1/ERP/ORDERS" in pv


def test_end_to_end_view():
    cfg, store, n, e = _demo_tables_ready()
    e2e = store.read("lineage_end_to_end")
    row = e2e[(e2e.visual == "Revenue KPI (Overview)") & (e2e.source_column == "ORDER_AMT")]
    assert len(row) == 1 and row.iloc[0].hops >= 5


def _wait_ready(c, secs=30):
    import time

    t = time.time()
    while time.time() - t < secs:
        st = c.get("/api/status").json()
        if st["has_data"] and not st["loading"]:
            return st
        time.sleep(0.2)
    raise AssertionError("demo data never loaded")


def _wait_job(c, secs=60):
    import time

    t = time.time()
    while time.time() - t < secs:
        j = c.get("/api/refresh").json()
        if j["state"] != "running":
            return j
        time.sleep(0.1)
    raise AssertionError("job never finished")


def _approve_and_save(c, sess, name=None, as_new=False):
    """Map tables -> Map columns -> Preview -> Save, through the API, for every pair of the draft."""
    sid = sess["session_id"]
    pids = [p["id"] for p in sess["pairs"]]
    for pid in pids:  # level 1: the table mapping, as suggested
        doc = c.get(f"/api/sessions/{sid}/pairs/{pid}").json()
        if doc["tables"]["approved"]:
            continue
        assert doc["groups"] == [] and doc["tables"]["rows"]
        assert c.put(f"/api/sessions/{sid}/pairs/{pid}", json={"rows": [], "approve": True}).status_code == 409
        trows = [{"group_id": r["group_id"], "sources": r["sources"], "targets": r["targets"], "selected": r["selected"]}
                 for r in doc["tables"]["rows"]]
        r = c.put(f"/api/sessions/{sid}/pairs/{pid}/tables", json={"rows": trows, "approve": True})
        assert r.status_code == 200, r.text
    for i, pid in enumerate(pids):  # level 2: the columns; approving the last one opens the preview
        doc = c.get(f"/api/sessions/{sid}/pairs/{pid}").json()
        assert doc["tables"]["approved"] and doc["groups"]
        rows = [{"group_id": r["group_id"], "sources": r["sources"], "targets": r["targets"], "selected": r["selected"]}
                for g in doc["groups"] for r in g["rows"]]
        assert rows and any(r["selected"] for r in rows)
        r = c.put(f"/api/sessions/{sid}/pairs/{pid}", json={"rows": rows, "approve": i == len(pids) - 1})
        assert r.status_code == 200, r.text
    assert r.json()["status"] == "preview"
    assert c.get("/api/view", params={"session": sid}).json()["payload"]["mode"] == "preview"
    r = c.post(f"/api/sessions/{sid}/save", json={"name": name, "as_new": as_new})
    assert r.status_code == 200, r.text
    return r.json()


def _create_lineage(c, source="Oracle", target="Power BI", name=""):
    r = c.post("/api/sessions", json={"name": name, "source": source, "target": target})
    assert r.status_code == 200, r.text
    _wait_job(c)
    sess = c.get("/api/sessions").json()["session"]
    assert sess and sess["is_new"] and [p["source"] for p in sess["pairs"]] == [source, "Databricks"]
    return _approve_and_save(c, sess, name or None)


def _build_versions(c):
    """The lineage 'Oracle → Power BI' (Oracle -> Databricks -> Power BI), saved once."""
    if any(x["target"] == "Power BI" and x["versions"] for x in c.get("/api/lineages").json()):
        return
    assert c.get("/api/sessions").json()["lineages"] == []  # the demo starts with no lineage
    res = _create_lineage(c)
    assert res["name"] == "Oracle → Power BI" and res["revision"] == 1


def _rows(df):
    from lineageiq import sessions as SS

    return [{"group_id": r.group_id, "sources": SS.pl(r.source_nodes), "targets": SS.pl(r.target_nodes),
             "selected": r.selected == "true"} for r in df.itertuples()]


def _map_lineage(cfg, store, sid, pcfg):
    """Pipeline level: suggest, approve every pair's table mapping, then its column mappings (-> preview)."""
    from lineageiq import sessions as SS
    from lineageiq.pipeline import save_groups, save_tables, suggest

    sess = SS.session_row(store.read("lineage_sessions"), sid)
    pairs = [SS.pair_of(pcfg, p) for p in SS.pl(sess["pair_ids"])]
    for p in pairs:
        if p["id"] in SS.tables_approved(sess):
            continue
        suggest(cfg, store, sid, p)
        g = store.read("lineage_mapping_groups")
        save_tables(cfg, store, sid, p, _rows(SS.tables_only(g[(g.session_id == sid) & (g.pair_id == p["id"])])), approve=True)
    out = None
    for i, p in enumerate(pairs):
        g = store.read("lineage_mapping_groups")
        cg = SS.columns_only(g[(g.session_id == sid) & (g.pair_id == p["id"])])
        out = save_groups(store, sid, p, _rows(cg), approve=i == len(pairs) - 1)
    return out


def test_api_endpoints():
    from fastapi.testclient import TestClient

    import server

    with TestClient(server.app) as c:
        _wait_ready(c)
        assert c.get("/api/health").json()["ready"] is True
        # session flow: suggestions wait in the IntelliMap; nothing of Oracle / Power BI is drawn before a save
        assert c.get("/api/dashboard").json()["kpis"]["visuals"] == 0
        _build_versions(c)
        d = c.get("/api/dashboard").json()
        assert d["kpis"]["visual_trace_pct"] == 100.0 and d["kpis"]["pending_review"] == 0
        vis = next(o for o in c.get("/api/nodes", params={"level": "column", "options": True}).json() if o["type"] == "pbi_visual")
        t = c.get("/api/trace", params={"node": vis["id"], "level": "column", "direction": "upstream"}).json()
        assert t["cards"] and t["edges"] and all("rows" in card for card in t["cards"])
        r = c.get("/api/export", params={"level": "table", "format": "pdf"})
        assert r.status_code == 200 and r.content[:4] == b"%PDF"
        assert c.get("/api/export", params={"level": "table", "format": "xml"}).status_code == 400
        assert c.get("/api/review").json() == []  # no version is being built
        assert c.post("/api/review/nope", json={"decision": "reject"}).status_code == 404
        # saved versions are locked: every edit is refused with 409
        v1 = next(v for v in c.get("/api/versions").json() if v["version"] == 1)
        sid1 = v1["session_id"]
        assert c.put(f"/api/sessions/{sid1}/pairs/oracle-databricks", json={"rows": [], "approve": True}).status_code == 409
        assert c.post(f"/api/sessions/{sid1}/save").status_code == 409
        assert c.delete(f"/api/sessions/{sid1}").status_code == 409
        oc = "ORACLE:ERP.ORDERS.ORDER_AMT"
        assert c.put("/api/edits/name", params={"node": oc}, json={"name": "x"}).status_code == 409
        assert c.get("/api/view").json()["payload"]["editable"] is False
        assert c.get("/api/sessions/nope/pairs/oracle-databricks").status_code == 404
        assert c.get("/api/view", params={"version": 9}).status_code == 404
        # whole-lineage views: table cards, and a system-to-system flow with readable system names
        tv = c.get("/api/overview", params={"level": "table"}).json()
        assert tv["cards"] and tv["edges"] and all(not card["rows"] for card in tv["cards"])
        sv = c.get("/api/overview", params={"level": "system"}).json()
        assert {card["name"] for card in sv["cards"]} >= {"Oracle", "Databricks", "Power BI"}
        assert all(e["label"].endswith(("link", "links")) for e in sv["edges"])
        assert {("sys:Oracle", "sys:Databricks"), ("sys:Databricks", "sys:Power BI")} <= {(e["source"], e["target"]) for e in sv["edges"]}
        doc = c.get("/api/sessions").json()
        assert doc["systems"]["Databricks"] and {x["system"] for x in doc["targets"]} >= {"Power BI", "Tableau"}
        assert [x["system"] for x in doc["sources"]] == ["Oracle"]

        # a second named lineage, Oracle -> Databricks -> Tableau; each lineage is viewed on its own
        pbi = next(x for x in c.get("/api/lineages").json() if x["name"] == "Oracle → Power BI")
        tab = _create_lineage(c, "Oracle", "Tableau", "Sales to Tableau")
        assert tab["revision"] == 1 and tab["name"] == "Sales to Tableau"
        lins = {x["name"]: x for x in c.get("/api/lineages").json()}
        assert set(lins) == {"Oracle → Power BI", "Sales to Tableau"} and lins["Sales to Tableau"]["target"] == "Tableau"
        only_tab = {card["name"] for card in c.get("/api/overview", params={"level": "system", "lineage": tab["lineage_id"]}).json()["cards"]}
        assert "Tableau" in only_tab and "Power BI" not in only_tab
        both = {card["name"] for card in c.get("/api/overview", params={"level": "system"}).json()["cards"]}
        assert {"Tableau", "Power BI"} <= both  # every saved lineage together
        assert c.get("/api/view", params={"lineage": "nope"}).status_code == 404

        # edit a saved lineage -> its revision 2; Save as -> a new lineage; the original is untouched
        r = c.post("/api/sessions", json={"lineage_id": pbi["lineage_id"]})
        assert r.status_code == 200
        sess = r.json()["session"]
        assert not sess["is_new"] and sess["base_revision"] == 1 and all(p["tables_approved"] for p in sess["pairs"])
        assert c.post("/api/sessions", json={"lineage_id": tab["lineage_id"]}).status_code == 400  # one draft at a time
        assert next(x for x in c.get("/api/lineages").json() if x["lineage_id"] == pbi["lineage_id"])["draft"]
        res = _approve_and_save(c, sess, "Oracle → Power BI (renamed)")
        assert res["lineage_id"] == pbi["lineage_id"] and res["revision"] == 2
        sess = c.post("/api/sessions", json={"lineage_id": pbi["lineage_id"]}).json()["session"]
        r = c.post(f"/api/sessions/{sess['session_id']}/step", json={"step": "preview"})
        assert r.status_code == 200
        assert c.post(f"/api/sessions/{sess['session_id']}/save", json={"name": "Sales to Tableau", "as_new": True}).status_code == 400
        copy = c.post(f"/api/sessions/{sess['session_id']}/save", json={"name": "Copy of sales", "as_new": True}).json()
        assert copy["lineage_id"] != pbi["lineage_id"] and copy["revision"] == 1
        lins = {x["name"]: x for x in c.get("/api/lineages").json()}
        assert set(lins) == {"Oracle → Power BI (renamed)", "Sales to Tableau", "Copy of sales"}
        assert lins["Oracle → Power BI (renamed)"]["versions"] == 2
        assert [v["revision"] for v in c.get("/api/versions", params={"lineage": pbi["lineage_id"]}).json()] == [2, 1]

        # delete: hidden everywhere, its saved rows stay
        assert c.delete(f"/api/lineages/{copy['lineage_id']}").status_code == 200
        assert "Copy of sales" not in {x["name"] for x in c.get("/api/lineages").json()}
        assert c.delete(f"/api/lineages/{copy['lineage_id']}").status_code == 404
        assert c.get("/api/view", params={"lineage": copy["lineage_id"]}).status_code == 404
        assert c.get("/api/view", params={"version": copy["version"]}).status_code == 200  # the rows are kept
        assert "/api/export" in c.get("/api/openapi.json").json()["paths"]


# ── restored from the earlier app: settings, status, refresh job, Databricks-style graph ──────────────
def test_settings_status_refresh_view(tmp_path, monkeypatch):
    import time

    from fastapi.testclient import TestClient

    import server
    from lineageiq import settings as SET

    monkeypatch.setattr(SET, "ENV_PATH", tmp_path / ".env")
    (tmp_path / ".env").write_text("GROQ_API_KEY=secret123\n", encoding="utf-8")
    monkeypatch.setenv("GROQ_API_KEY", "secret123")
    with TestClient(server.app) as c:
        _wait_ready(c)
        cfg = c.get("/api/config").json()
        assert {s["name"] for s in cfg["systems"]} == {"Oracle", "Databricks", "Power BI", "Tableau", "Other"} and cfg["methods"]
        s = c.get("/api/settings").json()
        assert s["sections"]["llm"]["GROQ_API_KEY"] == SET.MASK and "secret123" not in c.get("/api/settings").text
        r = c.put("/api/settings", json={"values": {"GROQ_API_KEY": SET.MASK, "LLM_MODEL": "m1"}})
        assert r.status_code == 200 and SET.read_env()["GROQ_API_KEY"] == "secret123" and SET.read_env()["LLM_MODEL"] == "m1"
        assert c.put("/api/settings", json={"values": {"PATH": "x"}}).status_code == 400
        # connection settings belong to a saved connection, not to .env
        assert c.put("/api/settings", json={"values": {"DATABRICKS_HOST": "https://x"}}).status_code == 400
        assert "app" not in s["sections"] and "databricks" not in s["sections"]
        monkeypatch.setenv("LLM_MODEL", "")
        time.sleep(0.3)
        _wait_ready(c)
        # refresh runs as a background job
        assert c.post("/api/refresh").status_code == 202
        for _ in range(100):
            j = c.get("/api/refresh").json()
            if j["state"] != "running":
                break
            time.sleep(0.1)
        assert j["state"] == "done" and j["last_run"]["links"] > 0
        st = c.get("/api/status").json()
        assert st["has_data"] and st["last_run"]["links"] > 0
        _wait_ready(c)
        _build_versions(c)  # no-op when saved already: saved versions survive the refresh
        v = c.get("/api/view").json()
        assert v["payload"]["cards"] and "default_focus" in v and v["payload"]["systems"]
        html = c.get("/api/view/html", params={"hops": 2}).text
        assert "__LINEAGE_DATA__" not in html and "Databricks" in html
        oc = "ORACLE:ERP.ORDERS.ORDER_AMT"
        imp = c.get("/api/impact", params={"node": oc}).json()
        assert imp["counts"]["visuals"] >= 1
        assert any(h["node_id"] == oc for h in c.get("/api/nodes", params={"q": "order_amt", "level": "column"}).json())
        n = c.get(f"/api/nodes/{oc}").json()
        assert n["downstream"] and c.get("/api/nodes/nope").status_code == 404
        assert c.get("/api/links").json()
        r = c.get("/api/export", params={"level": "column", "format": "openlineage"})
        assert r.status_code == 200 and r.json()


def test_saved_connections_secrets_masked_and_live_only_metadata(tmp_path, monkeypatch):
    """Connections are saved one file each (secrets never sent back); Databricks metadata is never copied."""
    from fastapi.testclient import TestClient

    import server
    from lineageiq import connections as CON
    from lineageiq import settings as SET
    from lineageiq.store import CachedStore, LocalMirror

    monkeypatch.setattr(SET, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setenv("LINEAGEIQ_CONNECTIONS_DIR", str(tmp_path / "connections"))
    monkeypatch.setattr(server, "_switch", lambda: None)  # keep the shared demo service as it is
    with TestClient(server.app) as c:
        assert c.get("/api/connections").json()["connections"] == []
        bad = c.post("/api/connections", json={"name": "Prod", "values": {"DATABRICKS_HOST": "https://a.cloud.databricks.com"}})
        assert bad.status_code == 400  # host, warehouse and catalog are needed
        vals = {"DATABRICKS_HOST": "https://a.cloud.databricks.com/browse?o=1", "DATABRICKS_TOKEN": "dapi-secret",
                "DATABRICKS_WAREHOUSE_ID": "w1", "LINEAGEIQ_CATALOG": "sales", "ORACLE_DSN": "h:1521/FREEPDB1"}
        r = c.post("/api/connections", json={"name": "Prod sales", "values": vals})
        assert r.status_code == 200
        cid = r.json()["id"]
        assert c.post("/api/connections", json={"name": "prod SALES", "values": vals}).status_code == 400
        lst = c.get("/api/connections").json()
        assert lst["active"] == cid and lst["connections"][0]["catalog"] == "sales" and lst["connections"][0]["systems"]["oracle"]
        one = c.get(f"/api/connections/{cid}").json()
        assert one["sections"]["databricks"]["DATABRICKS_TOKEN"] == SET.MASK and "dapi-secret" not in c.get(f"/api/connections/{cid}").text
        assert one["sections"]["databricks"]["DATABRICKS_HOST"] == "https://a.cloud.databricks.com"
        assert c.put(f"/api/connections/{cid}", json={"values": {"DATABRICKS_TOKEN": SET.MASK, "LINEAGEIQ_CATALOG": "sales2"}}).status_code == 200
        assert CON.values(cid)["DATABRICKS_TOKEN"] == "dapi-secret" and CON.values(cid)["LINEAGEIQ_CATALOG"] == "sales2"
        assert c.put(f"/api/connections/{cid}", json={"values": {"PATH": "x"}}).status_code == 400
        t = c.post("/api/connections/test/other", json={"values": {}}).json()
        assert t["ok"] is False and "metadata file" in t["message"]
        assert c.get("/api/connections/nope").status_code == 404
        assert c.delete(f"/api/connections/{cid}").status_code == 200
        assert c.get("/api/connections").json() == {**lst, "connections": [], "active": ""}

    # Databricks metadata (information_schema, lineage, view SQL) stays in memory: never in a table or on disk
    inner = MemoryStore()
    st = CachedStore(inner, mirror=LocalMirror(tmp_path / "mirror"))
    st.prepare()
    st.write("uc_columns", pd.DataFrame([{"table_fqn": "c.s.t", "column_name": "a", "data_type": "int", "ordinal": "1"}]))
    st.write("oracle_tables", pd.DataFrame([{"schema_name": "ERP", "table_name": "T", "object_type": "TABLE"}]))
    st.flush()
    assert len(st.read("uc_columns")) == 1 and "uc_columns" not in inner._t and not (tmp_path / "mirror" / "uc_columns.parquet").exists()
    assert "oracle_tables" in inner._t
    st.invalidate()
    assert len(st.read("uc_columns")) == 1  # kept: there is no copy to re-read it from
    assert not any("uc_columns" in d for d in S.ddl("c", "s"))


def test_versions_saved_before_named_lineages_become_one_lineage():
    """Versions saved before lineages had names (no lineage_id) are one lineage, named after its systems; editing
    it continues their numbering and nothing already saved is rewritten."""
    from lineageiq import sessions as SS
    from lineageiq import ui_config
    from lineageiq.pipeline import load_all, refresh_metadata, save_version, set_step, start_session
    from lineageiq.service import LineageService
    from lineageiq.store import CachedStore

    cfg = Config(mode="demo")
    store = CachedStore(MemoryStore())
    pcfg = ui_config.load()["pairs"]
    refresh_metadata(cfg, store)
    sid = start_session(store, {"source": "Oracle", "target": "Power BI"}, pcfg)["session_id"]
    _map_lineage(cfg, store, sid, pcfg)
    save_version(store, sid, "t")
    # make it look like the earlier app saved it: v1 (Oracle -> Databricks) and v2 (+ Power BI), no lineage ids
    v = store.read("lineage_versions")
    old = pd.concat([v.assign(version="1", pairs=SS.jl([pcfg[0]["id"]])), v.assign(version="2")], ignore_index=True)
    old["lineage_id"], old["revision"], old["lineage_name"] = "", "", ""
    sn, se, sg = (store.read(n) for n in ("lineage_saved_nodes", "lineage_saved_edges", "lineage_saved_groups"))
    store.write_many({"lineage_registry": store.read("lineage_registry").iloc[0:0]})
    store._cache["lineage_versions"] = old
    for n, df in (("lineage_saved_nodes", sn), ("lineage_saved_edges", se), ("lineage_saved_groups", sg)):
        store._cache[n] = pd.concat([df, df.assign(version="2")], ignore_index=True)
    store._cache["lineage_sessions"] = store.read("lineage_sessions").iloc[0:0]
    t = load_all(store)
    known = SS.lineages(t["lineage_registry"], t["lineage_versions"], pcfg)
    assert list(known) == [SS.LEGACY] and known[SS.LEGACY]["name"] == "Oracle → Power BI"
    svc = LineageService(cfg, store)
    lst = svc.lineages()
    assert len(lst) == 1 and lst[0]["versions"] == 2 and lst[0]["revision"] == 2 and lst[0]["latest_version"] == 2
    sid2 = start_session(store, {"lineage_id": SS.LEGACY}, pcfg)["session_id"]
    set_step(store, sid2, SS.PREVIEW)
    res = save_version(store, sid2, "t")
    assert (res["lineage_id"], res["revision"], res["version"]) == (SS.LEGACY, 3, 3)
    assert list(store.read("lineage_versions").lineage_id) == ["", "", SS.LEGACY]


def test_cached_store_skips_unchanged_writes():
    from lineageiq.store import CachedStore, MemoryStore

    inner = MemoryStore()
    calls = []
    orig = inner.write
    inner.write = lambda n, d: (calls.append(n), orig(n, d))[1]
    st = CachedStore(inner)
    df = pd.DataFrame([{"node_id": "a", "node_type": "x", "system": "s", "name": "n", "parent_id": ""}])
    assert st.write("lineage_nodes", df) is True and st.write("lineage_nodes", df) is False
    assert calls == ["lineage_nodes"] and len(st.read("lineage_nodes")) == 1


def test_manual_edits_survive_refresh():
    from lineageiq.service import LineageService

    cfg, store = run_demo()
    svc = LineageService(cfg, store)
    nodes, edges = svc._tables()
    live = edges[(edges.level == "column") & edges.status.isin(S.LIVE_STATUSES) & edges.source_node.str.startswith("ORACLE:")]
    src, tgt = live.iloc[0].source_node, live.iloc[0].target_node
    linked = set(zip(edges.source_node, edges.target_node))
    new_t = next(n for n in nodes[nodes.node_type == "uc_column"].node_id if (src, n) not in linked)

    svc.add_link(src, new_t, "Confirmed by the data owner")
    svc.remove_link(src, tgt)
    svc.rename(src, "Customer key")
    try:
        svc.add_link(src, src)
        raise AssertionError("self link accepted")
    except ValueError:
        pass

    def check():
        _, e = svc._tables()
        st = {(r.source_node, r.target_node): (r.method, r.status) for r in e.itertuples()}
        assert st[(src, new_t)] == ("manual", S.ACCEPTED)
        assert st[(src, tgt)][1] == S.REJECTED
        assert svc._node_records()[src]["name"] == "Customer key"
        cmap = store.read("lineage_column_map")
        assert ((cmap.source_node == src) & (cmap.target_node == new_t) & (cmap.method == "manual")).sum() == 1

    check()
    stitch_and_graph(cfg, store)  # a full re-stitch keeps the edits
    svc._invalidate()
    check()

    # undo everything: the removed link comes back with its old status, the manual one goes, the name resets
    for o in svc.overrides():
        svc.undo(o["override_id"])
    _, e = svc._tables()
    st = {(r.source_node, r.target_node): r.status for r in e.itertuples()}
    assert st[(src, tgt)] in S.LIVE_STATUSES and (src, new_t) not in st
    assert svc._node_records()[src]["name"] != "Customer key" and not svc.overrides()
    stitch_and_graph(cfg, store)
    cmap = store.read("lineage_column_map")
    assert cmap[(cmap.source_node == src) & (cmap.target_node == tgt)].status.iloc[0] in S.LIVE_STATUSES


def test_cardinality_and_group_expansion():
    from lineageiq import sessions as SS
    from lineageiq.pipeline import _node_info, load_all

    assert [SS.cardinality(a, b) for a, b in ((1, 1), (1, 3), (3, 1), (2, 2))] == ["1:1", "1:N", "N:1", "N:M"]
    cfg, store = run_demo()
    info = _node_info(load_all(store))
    a, b, x, y = "ORACLE:ERP.ORDERS.ORDER_AMT", "ORACLE:ERP.ORDERS.ORDER_DT", "uc:main.bronze.orders.order_amt", "uc:main.bronze.orders.order_dt"
    for n in (a, b, x, y):
        assert n in info, n
    g = pd.DataFrame([SS.group_record("s", "p", [a, b], [x, y], selected=True, transform="t"),
                      SS.group_record("s", "p", [a], [x], selected=True),
                      SS.group_record("s", "p", [b], [y], selected=False)])
    assert list(g.cardinality) == ["N:M", "1:1", "1:1"]
    cm = SS.expand(g, info)
    assert len(cm) == 4 and set(cm.group_id) == {g.group_id[0]}  # the shared edge belongs to the larger group
    assert all("transform: t" in r for r in cm.reason)
    # N:1 suggestions from the engine (one target computed from several sources) arrive unticked
    cross = pd.DataFrame([{"source_node": a, "target_node": x, "method": "ai", "confidence": 0.95, "status": S.AUTO,
                           "reason": "r", "group_id": "ai:x"},
                          {"source_node": b, "target_node": x, "method": "ai", "confidence": 0.95, "status": S.AUTO,
                           "reason": "r", "group_id": "ai:x"},
                          {"source_node": b, "target_node": y, "method": "exact", "confidence": 1.0, "status": S.AUTO,
                           "reason": "", "group_id": ""}])
    sg = SS.suggestion_groups("s", "p", cross)
    by = {r.cardinality: r for r in sg.itertuples()}
    assert by["N:1"].selected == "false" and by["N:1"].suggested_status == S.REVIEW and by["1:1"].selected == "true"


def test_named_lineages_lifecycle_lock_save_as_and_delete(monkeypatch):
    """A lineage is the whole path Source -> Databricks -> Target, named by the user. Map tables -> Map columns ->
    Preview -> Save gives revision 1; editing gives revision 2; Save as gives a new lineage; delete hides it."""
    import pytest

    from lineageiq import sessions as SS
    from lineageiq import ui_config
    from lineageiq.pipeline import (delete_lineage, load_all, refresh_metadata, reopen_tables, save_groups, save_tables,
                                    save_version, set_step, start_session, suggest)
    from lineageiq.store import CachedStore

    cfg = Config(mode="demo")
    store = CachedStore(MemoryStore())
    pcfg = ui_config.load()["pairs"]
    ora, pbi = pcfg[0], pcfg[1]

    refresh_metadata(cfg, store)  # first run: metadata and Databricks-internal lineage only
    assert set(store.read("lineage_nodes").system) == {"Databricks"}
    with pytest.raises(ValueError):
        start_session(store, {"source": "Power BI", "target": "Oracle"}, pcfg)  # not a source / target

    row = start_session(store, {"name": "", "source": "Oracle", "target": "Power BI"}, pcfg)
    sid, lid = row["session_id"], row["lineage_id"]
    assert row["lineage_name"] == "Oracle → Power BI" and SS.pl(row["pair_ids"]) == [ora["id"], pbi["id"]]
    with pytest.raises(ValueError):
        start_session(store, {"source": "Oracle", "target": "Tableau"}, pcfg)  # one draft at a time
    res = suggest(cfg, store, sid, ora)
    assert res["suggested"] > 0 and res["auto_ticked"] > 0
    assert set(store.read("lineage_nodes").system) == {"Databricks"}  # nothing drawn while mapping

    # level 1: tables. Column mapping waits until the table mapping is approved
    g = store.read("lineage_mapping_groups")
    tg = SS.tables_only(g[(g.session_id == sid) & (g.pair_id == ora["id"])])
    assert len(tg) and (tg.selected == "true").any() and set(tg.method) >= {"declared"}
    with pytest.raises(SS.Locked):
        save_groups(store, sid, ora, [])
    with pytest.raises(SS.Locked):
        set_step(store, sid, SS.PREVIEW)
    trows = _rows(tg)
    with pytest.raises(ValueError):  # wrong direction
        save_tables(cfg, store, sid, ora, [{"sources": trows[0]["targets"], "targets": trows[0]["sources"], "selected": True}])
    with pytest.raises(ValueError):  # nothing ticked
        save_tables(cfg, store, sid, ora, [{**r, "selected": False} for r in trows], approve=True)
    assert save_tables(cfg, store, sid, ora, trows, approve=True)["approved"]
    assert reopen_tables(store, sid, ora["id"])["tables_approved"] == []
    assert save_tables(cfg, store, sid, ora, trows, approve=True)["approved"]
    g = store.read("lineage_mapping_groups")
    rows = _rows(SS.columns_only(g[(g.session_id == sid) & (g.pair_id == ora["id"])]))
    dropped = rows[0]
    dropped["selected"] = False
    n1 = {"sources": ["ORACLE:ERP.ORDERS.ORDER_AMT", "ORACLE:ERP.ORDERS.ORDER_DT"],
          "targets": ["uc:main.bronze.orders.order_amt"], "transform": "amount by date", "selected": True}
    rows.append(n1)
    with pytest.raises(ValueError):  # wrong direction
        save_groups(store, sid, ora, [{"sources": n1["targets"], "targets": n1["sources"], "selected": True}])
    with pytest.raises(KeyError):
        save_groups(store, sid, ora, [{"sources": ["nope"], "targets": n1["targets"], "selected": True}])
    with pytest.raises(SS.Locked):  # the Power BI pair's table mapping is not approved yet
        save_groups(store, sid, ora, rows, approve=True)
    save_groups(store, sid, ora, rows)
    out = _map_lineage(cfg, store, sid, pcfg)
    assert out["status"] == SS.PREVIEW
    from lineageiq.pipeline import compose
    _, _, e = compose(load_all(store), SS.session_row(store.read("lineage_sessions"), sid), pcfg)
    live = e[e.status.isin(S.LIVE_STATUSES)]
    pairs_live = set(zip(live.source_node, live.target_node))
    assert ("ORACLE:ERP.ORDERS.ORDER_DT", "uc:main.bronze.orders.order_amt") in pairs_live
    assert (dropped["sources"][0], dropped["targets"][0]) not in pairs_live
    assert set(store.read("lineage_nodes").system) == {"Databricks"}  # the preview is not the saved lineage
    with pytest.raises(SS.Locked):  # mapping is changed only after going back to the mapping step
        save_groups(store, sid, ora, rows)

    v1 = save_version(store, sid, "tester")
    assert v1["version"] == 1 and v1["revision"] == 1 and v1["lineage_id"] == lid and v1["snapshot_path"].endswith("v1.json")
    assert {"Oracle", "Databricks", "Power BI"} <= set(store.read("lineage_nodes").system)
    v1_edges = store.read("lineage_saved_edges")
    with pytest.raises(SS.Locked):
        save_groups(store, sid, ora, rows)
    with pytest.raises(SS.Locked):
        set_step(store, sid, SS.DRAFT)
    with pytest.raises(PermissionError):  # append-only: a stored version cannot be written again
        store.append("lineage_versions", store.read("lineage_versions"))

    # a refresh never changes a saved lineage, and makes no LLM calls
    class Boom:
        name = "boom"

        def complete_json(self, *_a, **_k):
            raise AssertionError("LLM called on refresh")
    monkeypatch.setattr("lineageiq.pipeline.get_llm", lambda _cfg: Boom())
    refresh_metadata(cfg, store)
    monkeypatch.undo()
    assert store.read("lineage_saved_edges").equals(v1_edges)

    # edit: every ticked group and table mapping of revision 1 is carried over; saving gives revision 2
    sid2 = start_session(store, {"lineage_id": lid}, pcfg)["session_id"]
    base = store.read("lineage_mapping_groups")
    base = base[(base.session_id == sid2) & (base.origin == SS.BASE)]
    assert len(SS.columns_only(base[base.pair_id == ora["id"]])) == sum(r["selected"] for r in rows)
    set_step(store, sid2, SS.PREVIEW)  # both table mappings stay approved
    v2 = save_version(store, sid2, "tester", name="Sales path")
    assert (v2["lineage_id"], v2["revision"], v2["version"], v2["name"]) == (lid, 2, 2, "Sales path")
    se = store.read("lineage_saved_edges")
    assert se[se.version == "1"].reset_index(drop=True).equals(v1_edges.reset_index(drop=True))

    # Save as: a new lineage, revision 1; a second lineage to Tableau
    sid3 = start_session(store, {"lineage_id": lid}, pcfg)["session_id"]
    set_step(store, sid3, SS.PREVIEW)
    with pytest.raises(ValueError):
        save_version(store, sid3, "tester", name="sales PATH", as_new=True)  # the name is taken
    v3 = save_version(store, sid3, "tester", name="Sales copy", as_new=True)
    assert v3["lineage_id"] != lid and v3["revision"] == 1
    sid4 = start_session(store, {"source": "Oracle", "target": "Tableau"}, pcfg)["session_id"]
    _map_lineage(cfg, store, sid4, pcfg)
    v4 = save_version(store, sid4, "tester")
    t = load_all(store)
    known = SS.lineages(t["lineage_registry"], t["lineage_versions"], pcfg)
    assert sorted(x["name"] for x in known.values()) == ["Oracle → Tableau", "Sales copy", "Sales path"]
    assert {"Tableau", "Power BI"} <= set(store.read("lineage_nodes").system)  # all lineages together

    # delete: hidden from then on, its saved rows stay
    n_saved = len(store.read("lineage_saved_edges"))
    delete_lineage(store, v4["lineage_id"], "tester", pcfg)
    t = load_all(store)
    assert SS.lineages(t["lineage_registry"], t["lineage_versions"], pcfg)[v4["lineage_id"]]["deleted"]
    assert "Tableau" not in set(store.read("lineage_nodes").system)
    assert len(store.read("lineage_saved_edges")) == n_saved
    with pytest.raises(KeyError):
        start_session(store, {"lineage_id": v4["lineage_id"]}, pcfg)
    from lineageiq.graph import end_to_end
    assert len(end_to_end(store.read("lineage_nodes"), store.read("lineage_edges"))) > 0  # visuals reach Oracle


def test_review_queue_ticks_and_unticks_mapping_groups():
    from lineageiq import sessions as SS
    from lineageiq import ui_config
    from lineageiq.pipeline import make_store, refresh_metadata, start_session, suggest
    from lineageiq.service import LineageService

    cfg = Config(mode="demo", auto_threshold=1.01)  # nothing auto-accepted: every suggestion waits for review
    store = make_store(cfg)
    pcfg = ui_config.load()["pairs"]
    refresh_metadata(cfg, store)
    sid = start_session(store, {"source": "Oracle", "target": "Power BI"}, pcfg)["session_id"]
    suggest(cfg, store, sid, pcfg[0])
    svc = LineageService(cfg, store)
    q = svc.review()
    assert q and all(x["status"] == S.REVIEW and not x["selected"] for x in q)
    assert svc.session()["session"]["review_count"] == len(q)
    svc.decide(q[0]["map_id"], True)
    svc.decide(q[1]["map_id"], False)
    g = store.read("lineage_mapping_groups").set_index("group_id")
    assert g.loc[q[0]["map_id"], "selected"] == "true" and g.loc[q[1]["map_id"], "selected"] == "false"
    assert len(svc.review()) == len(q) - 2
    assert svc.session()["session"]["status"] == SS.DRAFT


def test_append_only_tables_upload_once_after_restart(tmp_path):
    """A saved version stored locally but not uploaded before a stop is uploaded on the next start, once."""
    from lineageiq.store import CachedStore, LocalMirror, MemoryStore

    remote = MemoryStore()

    class Slow(MemoryStore):
        def __init__(self, inner):
            super().__init__()
            self._t = inner._t

    s1 = CachedStore(Slow(remote), mirror=LocalMirror(tmp_path))
    s1.append("lineage_versions", pd.DataFrame([{"version": "1", "session_id": "s1"}]))
    assert remote.read("lineage_versions").empty
    s2 = CachedStore(Slow(remote), mirror=LocalMirror(tmp_path))
    s2.prepare()
    assert s2.flush(10)
    s2.append("lineage_versions", pd.DataFrame([{"version": "2", "session_id": "s2"}]))
    assert s2.flush(10)
    s3 = CachedStore(Slow(remote), mirror=LocalMirror(tmp_path))
    s3.prepare()  # nothing is pending: pushing again would add nothing anyway
    assert s3.flush(10)
    assert remote.read("lineage_versions").version.tolist() == ["1", "2"]


def test_local_copy_survives_restart_before_upload(tmp_path):
    """Saved locally but not yet uploaded when the app stopped: the next start uploads it and never
    lets the older remote copy overwrite it."""
    from lineageiq.store import CachedStore, LocalMirror, MemoryStore

    remote = MemoryStore()
    old = pd.DataFrame([{"pair_id": "old", "status": "draft"}])
    remote.write("lineage_pairs", old)

    class Slow(MemoryStore):  # an inner store that is never reached in the first session
        def __init__(self, inner):
            super().__init__()
            self._t = inner._t

    s1 = CachedStore(Slow(remote), mirror=LocalMirror(tmp_path))
    new = pd.DataFrame([{"pair_id": "new", "status": "approved"}])
    s1.write("lineage_pairs", new)  # writer waits for prepare(), which never runs: like a stop mid-upload
    assert remote.read("lineage_pairs").pair_id.tolist() == ["old"]

    s2 = CachedStore(Slow(remote), mirror=LocalMirror(tmp_path))
    assert s2.read("lineage_pairs").pair_id.tolist() == ["new"]
    s2.prepare()
    assert s2.sync(["lineage_pairs"]) == []  # the newer local copy is not replaced
    assert s2.flush(10)
    assert remote.read("lineage_pairs").pair_id.tolist() == ["new"]
    assert LocalMirror(tmp_path).dirty() == set()


def test_tableau_as_third_system_and_other_tool_file(tmp_path, monkeypatch):
    """The lineage Oracle -> Databricks -> Tableau (two-level mapping: tables, then columns); any other tool is
    read from a metadata file under the name the user gives it."""
    from lineageiq import sessions as SS
    from lineageiq import ui_config
    from lineageiq.collectors.bi_file import BIFileCollector
    from lineageiq.pipeline import _table_info, load_all, refresh_metadata, save_version, start_session
    from lineageiq.store import CachedStore

    cfg = Config(mode="demo")
    store = CachedStore(MemoryStore())
    pcfg = ui_config.load()["pairs"]
    ora, tab = pcfg[0], next(p for p in pcfg if p["target"] == "Tableau")
    refresh_metadata(cfg, store)

    sid = start_session(store, {"source": "Oracle", "target": "Tableau"}, pcfg)["session_id"]
    _map_lineage(cfg, store, sid, pcfg)
    g = store.read("lineage_mapping_groups")
    tg = SS.tables_only(g[(g.session_id == sid) & (g.pair_id == tab["id"])])
    cg = SS.columns_only(g[(g.session_id == sid) & (g.pair_id == tab["id"])])
    assert {"declared"} == set(tg.method) and len(tg) == 2  # the data source's declared tables
    by = {SS.pl(r.target_nodes)[0].rsplit(".", 1)[-1]: r for r in cg.itertuples()}
    assert by["Revenue"].method == "declared" and by["Customer Id"].method == "rule"  # declared, then by name
    assert by["Order Date"].confidence == 0.8 and by["Revenue"].selected == "true"
    v1 = save_version(store, sid, "t")
    nodes, edges = store.read("lineage_nodes"), store.read("lineage_edges")
    assert "Tableau" in set(nodes.system) and "Power BI" not in set(nodes.system)
    feeds = edges[(edges.relationship == "FEEDS") & (edges.level == "column")]
    assert ("uc:main.gold.fact_sales.revenue", "bi:Tableau:Sales Analytics/fact_sales.Revenue") in set(zip(feeds.source_node, feeds.target_node))
    assert v1["revision"] == 1 and v1["name"] == "Oracle → Tableau"
    assert ora["id"] in SS.pl(store.read("lineage_versions").pairs.iloc[0])

    # N:M table mapping -> one column block holding both tables' columns, named table.column
    tinfo = _table_info(load_all(store))
    two = ["uc:main.gold.fact_sales", "uc:main.gold.dim_customer"]
    g = pd.DataFrame([SS.group_record("s", "p", two, ["bi:Tableau:Sales Analytics/fact_sales"], level=SS.TABLE, selected=True)])
    b = SS.blocks(g, tinfo)[0]
    assert b["via"].startswith("N:1") and {"fact_sales.revenue", "dim_customer.customer_name"} <= {c["name"] for c in b["source"]["cols"]}

    # another tool from a file, under its own name
    f = tmp_path / "looker.csv"
    f.write_text("container,table_name,column_name,data_type,source_table,source_column\n"
                 "Sales,orders,Revenue,number,main.gold.fact_sales,revenue\n,orders,Order Date,date,main.gold.fact_sales,\n", encoding="utf-8")
    got = BIFileCollector("Looker", str(f)).collect()
    assert set(got["bi_tables"].container) == {"Sales", "looker"} and len(got["bi_columns"]) == 2
    monkeypatch.setenv("OTHER_SYSTEM_NAME", "Looker")
    ui = ui_config.load()
    assert "Looker" in {s["name"] for s in ui["systems"]}
    assert next(p for p in ui["pairs"] if p["id"] == "databricks-other")["label"] == "Databricks → Looker"


def test_open_session_from_before_the_table_level_is_upgraded():
    from lineageiq import sessions as SS
    from lineageiq import ui_config
    from lineageiq.pipeline import refresh_metadata, save_version, set_step, start_session, upgrade_open_session
    from lineageiq.store import CachedStore

    cfg = Config(mode="demo")
    store = CachedStore(MemoryStore())
    pcfg = ui_config.load()["pairs"]
    ora = pcfg[0]
    refresh_metadata(cfg, store)
    sid = start_session(store, {"source": "Oracle", "target": "Power BI"}, pcfg)["session_id"]
    _map_lineage(cfg, store, sid, pcfg)
    lid = save_version(store, sid, "t")["lineage_id"]
    # a correction version opened by the earlier app: no tables_approved, no table rows
    sid2 = start_session(store, {"lineage_id": lid}, pcfg)["session_id"]
    g = store.read("lineage_mapping_groups")
    store.write_many({"lineage_sessions": SS.update_session(store.read("lineage_sessions"), sid2, tables_approved=None),
                      "lineage_mapping_groups": g[~((g.session_id == sid2) & SS.is_table(g))]})
    assert upgrade_open_session(store) is True and upgrade_open_session(store) is False
    sess = SS.session_row(store.read("lineage_sessions"), sid2)
    assert SS.tables_approved(sess) == [ora["id"], pcfg[1]["id"]]
    g = store.read("lineage_mapping_groups")
    assert len(SS.tables_only(g[(g.session_id == sid2) & (g.pair_id == ora["id"])])) == 2
    set_step(store, sid2, SS.PREVIEW)  # allowed: the base pair's table mapping counts as approved


class _FakeLLM:
    name = "fake-ai"

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def complete_json(self, system, user):
        self.calls.append(user)
        return self.answers(user)


def test_ai_scores_guessed_tables_and_columns_of_ticked_table_pairs():
    """Table pairs guessed from names are scored by the AI on their columns (confirmed ones get its confidence,
    unconfirmed ones drop); the columns of a ticked table mapping nothing declared are matched too."""
    import json as _json
    from lineageiq import pipeline as PL, sessions as SS, schema as S
    from lineageiq.config import Config

    col = lambda n, d="VARCHAR": {"id": f"c:{n}", "name": n, "dtype": d}
    tinfo = {"t:src": ("Oracle", "ERP.ORDERS", [dict(col("ID"), id="s:id"), dict(col("QTY"), id="s:qty")]),
             "t:a": ("Databricks", "main.raw.raw_orders", [dict(col("id"), id="a:id"), dict(col("qty"), id="a:qty")]),
             "t:b": ("Databricks", "main.raw.purchase_orders", [dict(col("vendor"), id="b:vendor")])}
    guess = lambda t, why: SS.group_record("s1", "p", ["t:src"], [t], origin=SS.SUGGESTED, level=SS.TABLE, method="rule",
                                           confidence=0.65, suggested_status=S.REVIEW, selected=False, reason=why)
    fresh = pd.DataFrame([guess("t:a", "Similar table name"), guess("t:b", "Similar table name")], columns=S.TABLES["lineage_mapping_groups"])
    llm = _FakeLLM(lambda u: {"matches": [{"source": "ERP.ORDERS", "target": "main.raw.raw_orders", "confidence": 0.93, "reason": "same fields"}]})
    out = PL._ai_score_tables(Config(), llm, tinfo, fresh)
    by_t = {SS.pl(r.target_nodes)[0]: r for r in out.itertuples()}
    assert len(out) == 2 and by_t["t:a"].method == "ai" and by_t["t:a"].confidence == 0.93
    assert by_t["t:a"].suggested_status == S.AUTO and by_t["t:a"].selected == "false"  # never ticked for the person
    assert by_t["t:b"].method == "rule" and by_t["t:b"].confidence == 0.65 and "not confirmed by the AI" in by_t["t:b"].reason  # kept, marked

    tg = pd.DataFrame([SS.group_record("s1", "p", ["t:src"], ["t:a"], origin=SS.SUGGESTED, level=SS.TABLE, method="declared",
                                       confidence=1.0, suggested_status=S.AUTO, selected=True, reason="x")], columns=S.TABLES["lineage_mapping_groups"])
    cross = PL._approved_pairs_cross(Config(), _FakeLLM(lambda u: {"matches": []}), tinfo, tg, pd.DataFrame(columns=S.TABLES["lineage_column_map"]))
    assert {(r.source_node, r.target_node) for r in cross.itertuples()} == {("s:id", "a:id"), ("s:qty", "a:qty")}


def test_ai_answer_shapes_are_all_read():
    from lineageiq.llm import matches_of

    m = {"source": "A", "target": "B", "confidence": 0.9}
    assert matches_of({"matches": [m]}) == [m] and matches_of([m]) == [m] and matches_of(m) == [m]
    assert matches_of({"matches": None}) == [] and matches_of("nope") == [] and matches_of([1, m]) == [m]


def test_one_direction_lineages_and_add_to_existing():
    """Databricks is always one end. A lineage may start with just one direction and be extended later."""
    import pytest

    from lineageiq import sessions as SS
    from lineageiq import ui_config
    from lineageiq.pipeline import refresh_metadata, save_version, start_session
    from lineageiq.store import CachedStore

    cfg = Config(mode="demo")
    store = CachedStore(MemoryStore())
    pcfg = ui_config.load()["pairs"]
    refresh_metadata(cfg, store)

    with pytest.raises(ValueError):  # Databricks on neither side
        start_session(store, {"name": "x", "source": "", "target": ""}, pcfg)
    with pytest.raises(ValueError):
        start_session(store, {"name": "x", "source": "Databricks", "target": "Databricks"}, pcfg)

    row = start_session(store, {"name": "Sales into Databricks", "source": "Oracle", "target": ""}, pcfg)
    assert SS.pl(row["pair_ids"]) == ["oracle-databricks"]
    assert row["target_system"] == ""
    sid = row["session_id"]
    from lineageiq.pipeline import set_step
    _map_lineage(cfg, store, sid, pcfg)
    set_step(store, sid, SS.PREVIEW)
    saved = save_version(store, sid, "tester", name="Sales into Databricks")
    lid = saved["lineage_id"]
    known = SS.lineages(store.read("lineage_registry"), store.read("lineage_versions"), pcfg)
    assert known[lid]["target"] == "" and known[lid]["source"] == "Oracle"

    with pytest.raises(ValueError):  # the source end is already Oracle, so it can't become Tableau
        start_session(store, {"lineage_id": lid, "source": "Tableau", "target": ""}, pcfg)
    with pytest.raises(ValueError):  # the combined lineage needs its own, different name
        start_session(store, {"lineage_id": lid, "name": "Sales into Databricks", "source": "", "target": "Power BI"}, pcfg)
    ext = start_session(store, {"lineage_id": lid, "name": "Sales to Power BI", "source": "", "target": "Power BI"}, pcfg)
    assert ext["lineage_name"] == "Sales to Power BI"
    assert SS.pl(ext["pair_ids"]) == ["oracle-databricks", "databricks-powerbi"]
    assert ext["target_system"] == "Power BI"
    _map_lineage(cfg, store, ext["session_id"], pcfg)
    set_step(store, ext["session_id"], SS.PREVIEW)
    both = save_version(store, ext["session_id"], "tester")
    assert both["lineage_id"] != lid
    known = SS.lineages(store.read("lineage_registry"), store.read("lineage_versions"), pcfg)
    assert known[lid]["target"] == "" and known[lid]["name"] == "Sales into Databricks"  # the original is untouched
    assert known[both["lineage_id"]]["target"] == "Power BI" and known[both["lineage_id"]]["name"] == "Sales to Power BI"
