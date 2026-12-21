import requests
from mstrio.connection import Connection

from .common import _post_instance
from .constants import CUBE_SUBTYPES, NA_NOT_EXPOSED, _EMBEDDED_DERIVED_METRIC_NOTE, _REQUEST_TIMEOUT
from .filters import format_filter_expression
from .grid import parse_grid, parse_grid_sorts, parse_grid_thresholds, parse_grid_units
from .metric_reconstruction import _reconstruct_unresolved_derived_metrics, _reconstruct_via_dataset_metrics, _reconstruct_via_indicator_attributes, _row_attribute_values
from .sql_lineage import enrich_metric_formulas, lookup_field_lineage, parse_field_lineage


def extract_report_metadata(
    conn: Connection, obj_id: str, obj_name: str, subtype: int | None = None,
    dataset_metrics_cache: dict | None = None,
) -> dict:
    dataset_metrics_cache = {} if dataset_metrics_cache is None else dataset_metrics_cache
    base = conn.base_url.rstrip("/")
    result = {
        "id": obj_id, "name": obj_name,
        "attributes": [], "metrics": [], "prompts": [],
        "tables_accessed": "", "field_lineage": {}, "vldb": "not checked", "error": "",
        "is_freeform_sql": False,
        "dataset_id": "", "dataset_name": "",
        "units": [], "sorts": [], "thresholds": [],
    }

    if subtype in CUBE_SUBTYPES:
        result["dataset_id"] = obj_id
        result["dataset_name"] = obj_name
    else:
        src = conn._session.get(f"{base}/api/reports/{obj_id}", timeout=_REQUEST_TIMEOUT)
        if src.status_code == 200:
            source = src.json().get("source") or {}
            result["dataset_id"] = source.get("id", "")
            result["dataset_name"] = source.get("name", "")
        else:
            result["dataset_id"] = f"N/A — source lookup failed (HTTP {src.status_code})"
            result["dataset_name"] = result["dataset_id"]

    try:
        resp = _post_instance(conn._session, f"{base}/api/v2/reports/{obj_id}/instances")
    except requests.exceptions.RequestException as e:
        result["error"] = f"instance creation failed: {e}"
        return result
    if resp.status_code != 200:
        result["error"] = f"instance creation failed: HTTP {resp.status_code}"
        return result
    inst = resp.json()
    instance_id = inst.get("instanceId")
    grid = inst.get("definition", {}).get("grid", {}) or {}
    result["attributes"], result["metrics"] = parse_grid(grid)
    result["units"] = parse_grid_units(grid)
    result["sorts"] = parse_grid_sorts(grid)
    result["thresholds"] = parse_grid_thresholds(grid)
    result["is_freeform_sql"] = bool(inst.get("definition", {}).get("isFreeformSql"))

    p = conn._session.get(f"{base}/api/reports/{obj_id}/prompts", timeout=_REQUEST_TIMEOUT)
    if p.status_code == 200:
        result["prompts"] = [pr.get("name", pr.get("id", "?")) for pr in p.json()] if isinstance(p.json(), list) else []

    sql_statement = ""
    if instance_id:
        s = conn._session.get(f"{base}/api/v2/reports/{obj_id}/instances/{instance_id}/sqlView", timeout=_REQUEST_TIMEOUT)
        if s.status_code == 200:
            sql_statement = s.json().get("sqlStatement", "")
            result["tables_accessed"] = sql_statement[:2000]
            result["field_lineage"] = parse_field_lineage(sql_statement)

    for a in result["attributes"]:
        a["table"], a["column"] = lookup_field_lineage(result["field_lineage"], a.get("name", ""))
    for m in result["metrics"]:
        m["table"], m["column"] = lookup_field_lineage(result["field_lineage"], m.get("name", ""))
    enrich_metric_formulas(result["metrics"], sql_statement)
    raw_rows = inst.get("data", {}).get("metricValues", {}).get("raw", []) or []
    _reconstruct_unresolved_derived_metrics(result["metrics"], raw_rows)
    _reconstruct_via_dataset_metrics(
        conn, result["metrics"], raw_rows, [a["id"] for a in result["attributes"] if a.get("id")],
        result["dataset_id"], dataset_metrics_cache,
        row_attr_values=_row_attribute_values(grid, inst.get("data", {})),
    )
    _reconstruct_via_indicator_attributes(conn, result["metrics"], raw_rows, result["dataset_id"], dataset_metrics_cache)
    for m in result["metrics"]:
        if m.get("formula") == _EMBEDDED_DERIVED_METRIC_NOTE:
            m["formula"] = ""
        if m.get("table") == _EMBEDDED_DERIVED_METRIC_NOTE:
            m["table"] = ""
        if m.get("column") == _EMBEDDED_DERIVED_METRIC_NOTE:
            m["column"] = ""

    v = conn._session.get(f"{base}/api/model/reports/{obj_id}/applicableVldbProperties", timeout=_REQUEST_TIMEOUT)
    if v.status_code == 200:
        props = v.json()
        result["vldb"] = f"{len(props)} applicable VLDB properties" if isinstance(props, list) else "available"
    else:
        result["vldb"] = "not available for this report subtype"

    fr = conn._session.get(f"{base}/api/model/reports/{obj_id}", timeout=_REQUEST_TIMEOUT)
    if fr.status_code == 200:
        grid_def = fr.json().get("grid") or {}
        view_filter = grid_def.get("viewFilter")
        result["filter"] = format_filter_expression(view_filter)
        page_by_units = ((grid_def.get("viewTemplate") or {}).get("pageBy") or {}).get("units") or []
        result["page_by"] = ", ".join(u.get("name") for u in page_by_units if u.get("name"))
        result["page_by_fields"] = []
        for u in page_by_units:
            name = u.get("name")
            if not name:
                continue
            table, column = lookup_field_lineage(result["field_lineage"], name)
            result["page_by_fields"].append({"id": u.get("id"), "name": name, "table": table, "column": column})
    else:
        result["filter"] = ""
        result["page_by"] = ""
        result["page_by_fields"] = []

    return result


def extract_pixelperfect_metadata(conn: Connection, obj_id: str, obj_name: str) -> dict | None:
    base = conn.base_url.rstrip("/")
    result = {
        "id": obj_id, "name": obj_name, "source_type": "Pixel-Perfect Document",
        "attributes": [], "metrics": [], "prompts": [],
        "tables_accessed": "", "field_lineage": {},
        "vldb": "N/A — VLDB overrides are a Report-only concept, do not apply to Documents",
        "error": "", "is_freeform_sql": False,
        "dataset_id": "", "dataset_name": "",
        "layout_count": 0, "visualization_count": 0,
    }

    d = conn._session.get(f"{base}/api/documents/{obj_id}/definition", timeout=_REQUEST_TIMEOUT)
    if d.status_code != 200:
        return None
    definition = d.json()

    layouts = definition.get("layouts", []) or []
    viz_count = sum(len(lay.get("visualizations", []) or []) for lay in layouts)
    if viz_count == 0:
        return None
    result["layout_count"] = len(layouts)
    result["visualization_count"] = viz_count

    datasets = definition.get("datasets", []) or []
    if len(datasets) == 1:
        result["dataset_id"] = datasets[0].get("id", "")
        result["dataset_name"] = datasets[0].get("name", "")
        for a in datasets[0].get("availableObjects", []) or []:
            entry = {"id": a.get("id"), "name": a.get("name"),
                      "derived": bool(a.get("derived")), "placement_confirmed": False}
            (result["metrics"] if a.get("type") == "metric" else result["attributes"]).append(entry)
    elif len(datasets) == 0:
        result["dataset_id"] = result["dataset_name"] = "N/A — document has no datasets"
    else:
        result["dataset_id"] = result["dataset_name"] = (
            f"ambiguous — document has {len(datasets)} datasets, per-field attribution not available"
        )

    p = conn._session.get(f"{base}/api/documents/{obj_id}/prompts", timeout=_REQUEST_TIMEOUT)
    if p.status_code == 200 and isinstance(p.json(), list):
        result["prompts"] = [pr.get("name", pr.get("id", "?")) for pr in p.json()]

    try:
        inst = _post_instance(conn._session, f"{base}/api/documents/{obj_id}/instances")
    except requests.exceptions.RequestException as e:
        result["error"] = (
            f"instance creation failed: {e} — table/column/formula lineage not attempted "
            f"(the datasets' declared field list above is still populated)"
        )
        inst = None
    if inst is not None and inst.status_code == 201:
        instance_id = inst.json().get("mid")
        qd = conn._session.get(f"{base}/api/documents/{obj_id}/instances/{instance_id}/queryDetails", timeout=_REQUEST_TIMEOUT)
        if qd.status_code == 200:
            sql_chunks = [
                g.get("queryDetails", "")
                for lay in qd.json().get("layouts", []) or []
                for g in lay.get("gridGraphs", []) or []
                if g.get("queryDetails")
            ]
            full_sql = "\n".join(sql_chunks)
            result["tables_accessed"] = full_sql[:2000]
            result["field_lineage"] = parse_field_lineage(full_sql)
            for a in result["attributes"]:
                a["table"], a["column"] = lookup_field_lineage(result["field_lineage"], a.get("name", ""))
            for m in result["metrics"]:
                m["table"], m["column"] = lookup_field_lineage(result["field_lineage"], m.get("name", ""))
            enrich_metric_formulas(result["metrics"], full_sql)
    elif inst is not None:
        result["error"] = (
            f"instance creation failed: HTTP {inst.status_code} — table/column/formula lineage not attempted "
            f"(the datasets' declared field list above is still populated)"
        )

    for a in result["attributes"]:
        a.setdefault("table", NA_NOT_EXPOSED)
        a.setdefault("column", NA_NOT_EXPOSED)
    for m in result["metrics"]:
        m.setdefault("table", NA_NOT_EXPOSED)
        m.setdefault("column", NA_NOT_EXPOSED)
        m.setdefault("formula", NA_NOT_EXPOSED)

    return result
