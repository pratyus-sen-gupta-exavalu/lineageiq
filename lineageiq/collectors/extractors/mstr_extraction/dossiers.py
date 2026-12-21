import logging
import re

import requests
from mstrio.connection import Connection

from .common import _get_instance, _post_instance
from .constants import NA_NOT_EXPOSED, _EMBEDDED_DERIVED_METRIC_NOTE, _REQUEST_TIMEOUT
from .dossier_layout import build_dossier_layout, fetch_dossier_delta
from .filters import _selector_support_value, filter_control_type, get_dossier_filter_elements, get_filter_definition_text, parse_dossier_filter
from .grid import _dataset_object_ids, _page_visualizations, flatten_compound_grid, parse_grid, parse_grid_sorts, parse_grid_thresholds, parse_grid_units, resolve_visualization_dataset
from .histogram import histogram_chart_config
from .metric_reconstruction import _reconstruct_unresolved_derived_metrics, _reconstruct_via_dataset_metrics, _reconstruct_via_indicator_attributes
from .reports import extract_pixelperfect_metadata
from .session import get_object_info
from .sql_lineage import _normalize_field_name, enrich_metric_formulas, infer_date_part, lookup_field_lineage, lookup_field_lineage_fuzzy, parse_cube_relationship_sources, parse_cube_sql_formulas, parse_custom_query_sql, parse_field_lineage, parse_warehouse_sql_lineage


_logger = logging.getLogger(__name__)



def _object_data_type(obj: dict) -> str | None:
    """A dataset object's data type: an attribute's ID (first) form type, a metric's own."""
    forms = obj.get("forms") or []
    return (forms[0] or {}).get("dataType") if forms else obj.get("dataType")


def _has_real_column(m: dict) -> bool:
    col = m.get("column")
    return col not in (None, "", NA_NOT_EXPOSED) and not str(col).startswith("N/A")


def _apply_cube_sql_formulas(metrics: list[dict], cube_formulas: dict[str, tuple[str, list[str]]]) -> None:
    """
    Formulas an in-memory cube's own query steps reveal
    (sql_lineage.parse_cube_sql_formulas) -> the visualization's still
    unresolved metrics. Matched by name first; then, when exactly ONE
    metric is still unresolved and exactly ONE aggregate is unclaimed,
    those two are the same thing whatever each is called -- MicroStrategy
    names a derived metric's column after its definition, not its display
    name (confirmed live: "# Policy" is computed as [PolicyCount], "# New
    Business" as [New Business Count], each alone on its visualization).
    A single-column aggregate also becomes the metric's own table/column
    lineage, so it goes live as a plain measure.
    """
    if not cube_formulas:
        return
    unclaimed = dict(cube_formulas)
    pending = []
    for m in metrics:
        if m.get("tableau_formula") or _has_real_column(m):
            continue
        key = next((k for k in unclaimed if lookup_field_lineage_fuzzy({k: 1}, m.get("name", ""))), None)
        if key is None:
            pending.append(m)
            continue
        _set_cube_formula(m, *unclaimed.pop(key))
    if len(pending) == 1 and len(unclaimed) == 1:
        _set_cube_formula(pending[0], *next(iter(unclaimed.values())))


def _set_cube_formula(m: dict, formula: str, tables: list[str]) -> None:
    m["tableau_formula"], m["formula_tables"] = formula, list(tables)
    simple = re.fullmatch(r"(SUM|AVG|MIN|MAX|COUNT|COUNTD)\(\[(\w+)\]\)", formula)
    if simple and len(tables) == 1:
        func, column = simple.groups()
        m["table"], m["column"] = tables[0], column
        m["formula"] = f"COUNT(DISTINCT {column})" if func == "COUNTD" else f"{func}({column})"
    else:
        m["formula"] = formula

def _derive_date_part_attributes(
    conn: Connection, attributes: list[dict], grid: dict, sql_text: str,
    lineage: dict[str, tuple[str, str]], object_cache: dict,
) -> None:
    """
    Warehouse lineage for dossier-derived date attributes ("Policy Start
    Year" = the year of Policystartdate): the cube's relationship table
    names the attribute each is derived from, and its own element values
    say which date part it is (sql_lineage.infer_date_part). Recorded as
    the source column plus a "PART(column)" formula, which the live
    Tableau datasource rebuilds as a DATEPART calculation. A visualization
    shows an attribute under its own display name ("Month"), not the
    object's ("Policy Start Year Month") -- the relationship table uses
    the object's, so that's looked up.
    """
    sources = parse_cube_relationship_sources(sql_text)
    if not sources:
        return
    units = {u.get("id"): u for u in (grid.get("rows") or []) + (grid.get("columns") or []) if u.get("type") == "attribute"}
    for a in attributes:
        if _has_real_column(a) or not a.get("id"):
            continue
        name = get_object_info(conn, a["id"], 12, object_cache).get("name") or a.get("name") or ""
        base = sources.get(_normalize_field_name(name)) or sources.get(_normalize_field_name(a.get("name") or ""))
        if not base:
            continue
        table, column = lookup_field_lineage(lineage, base)
        if table == NA_NOT_EXPOSED:
            continue
        values = [(e.get("formValues") or [None])[0] for e in (units.get(a["id"]) or {}).get("elements") or []]
        part = infer_date_part(name, values)
        if part:
            a["table"], a["column"], a["formula"] = table, column, f"{part}({column})"


def _extract_layout(conn: Connection, definition: dict, obj_id: str, result: dict) -> None:
    """
    Page layout, item geometry and visual formatting (see
    mstr_extraction.dossier_layout). Never fatal: the dossier's fields,
    lineage and filters are already complete by the time this runs, so a
    package that can't be exported or read costs only the layout, recorded
    in layout_status/layout_error rather than failing the dossier.
    """
    try:
        result["layout"] = build_dossier_layout(definition, fetch_dossier_delta(conn, obj_id))
        result["layout_status"] = "ok"
    except Exception as exc:
        _logger.warning("MicroStrategy extraction: layout for dossier %s (%s) unavailable: %s", result["name"], obj_id, exc)
        result["layout_status"], result["layout_error"] = "error", str(exc)


def extract_dossier_metadata(
    conn: Connection, obj_id: str, obj_name: str, dataset_metrics_cache: dict | None = None,
) -> dict:
    dataset_metrics_cache = {} if dataset_metrics_cache is None else dataset_metrics_cache
    base = conn.base_url.rstrip("/")
    result = {
        "id": obj_id, "name": obj_name,
        "datasets": [], "chapters": [], "visualizations": [], "error": "",
        "dataset_lineage": {}, "dataset_join_edges": {},
    }

    d = conn._session.get(f"{base}/api/v2/dossiers/{obj_id}/definition", timeout=_REQUEST_TIMEOUT)
    if d.status_code != 200:
        result["error"] = f"definition fetch failed: HTTP {d.status_code}"
        return result
    definition = d.json()

    for ds in definition.get("datasets", []) or []:
        available = ds.get("availableObjects", []) or []
        result["datasets"].append({
            "name": ds.get("name"), "id": ds.get("id"),
            "field_count": len(available),
            "available_objects": [
                {"id": a.get("id"), "name": a.get("name"), "type": a.get("type"),
                 "derived": bool(a.get("derived")), "data_type": _object_data_type(a)}
                for a in available
            ],
            "object_ids": sorted(_dataset_object_ids(ds)),
        })

    chapters = definition.get("chapters", []) or []
    viz_index: list[dict] = []
    result["filters"] = []
    page_ordinal = 0
    for ch in chapters:
        chapter_key = ch.get("key")
        chapter_name = ch.get("name")
        result["chapters"].append({
            "key": chapter_key, "name": chapter_name,
            "filters": ch.get("filters", []),
        })
        chapter_viz_keys: list[str] = []
        for pg in ch.get("pages", []) or []:
            page_key = pg.get("key")
            page_name = pg.get("name")
            for vz in _page_visualizations(pg):
                viz_index.append({
                    "chapter_key": chapter_key, "chapter": chapter_name,
                    "page_key": page_key, "page": page_name, "page_ordinal": page_ordinal,
                    "viz_key": vz.get("key"), "name": vz.get("name"), "type": vz.get("visualizationType"),
                    "viz_ordinal": len(viz_index),
                    "panel_stack_key": vz["panel_stack_key"], "panel_stack_name": vz["panel_stack_name"],
                    "panel_key": vz["panel_key"], "panel_name": vz["panel_name"],
                })
                chapter_viz_keys.append(vz.get("key"))
            for sel in pg.get("selectors", []) or []:
                result["filters"].append(parse_dossier_filter(sel, "page", chapter_key, page_key))
            page_ordinal += 1
        for flt in ch.get("filters", []) or []:
            parsed = parse_dossier_filter(flt, "chapter", chapter_key, None)
            parsed["targets"] = parsed["targets"] or list(chapter_viz_keys)
            result["filters"].append(parsed)

    data_type_by_object = {
        (o.get("id") or "").upper(): o["data_type"]
        for ds in result["datasets"] for o in ds["available_objects"] if o.get("data_type")
    }
    for f in result["filters"]:
        f["source_data_type"] = data_type_by_object.get((f.get("source_id") or "").upper())
        f["control_type"] = filter_control_type(f.get("selector_type"), f.get("display_style"), f["source_data_type"])

    filter_source_ids: dict[str, dict] = {}
    for f in result["filters"]:
        if f.get("source_id"):
            filter_source_ids.setdefault(f["source_id"], f)

    def _new_viz_entry(ix: dict) -> dict:
        return {
            **ix, "attributes": [], "metrics": [], "error": "",
            "dataset_id": None, "dataset_name": None, "dataset_resolution": None,
            "metrics_axis": None, "metrics_index": None,
            "units": [], "sorts": [], "thresholds": [], "chart_config": None,
        }

    if not viz_index:
        pp_meta = extract_pixelperfect_metadata(conn, obj_id, obj_name)
        if pp_meta:
            result["pixelperfect"] = pp_meta
            result["error"] = (
                "N/A — this is a pixel-perfect/Report Services layout, not an interactive dossier. "
                "Full content (attributes, metrics, table/column/formula lineage) extracted separately — "
                "see Reports / Report Content sheets, Source Type = \"Pixel-Perfect Document\"."
            )
        return result

    try:
        inst_resp = _post_instance(conn._session, f"{base}/api/dossiers/{obj_id}/instances")
    except requests.exceptions.RequestException as e:
        inst_resp = None
        result["error"] = f"instance creation failed: {e}"
    if inst_resp is None or inst_resp.status_code != 201:
        if inst_resp is not None:
            result["error"] = f"instance creation failed: HTTP {inst_resp.status_code}"
        for ix in viz_index:
            entry = _new_viz_entry(ix)
            entry["error"] = "no field bindings — instance creation failed"
            result["visualizations"].append(entry)
        result["layout_status"], result["layout_error"] = "skipped", "instance creation failed"
        return result
    instance_id = inst_resp.json().get("mid")

    for f in result["filters"]:
        f["available_elements"], f["available_elements_fetch_ok"] = get_dossier_filter_elements(
            conn, obj_id, instance_id, f.get("source_id"), f.get("source_type"),
        )
        if not _selector_support_value(f) and f.get("source_id"):
            # Nothing else describes this filter's condition (no summary, no
            # expression, no selected/available elements) -- typically a
            # chapter/page filter sourced from a saved Filter object, whose
            # actual boolean logic lives on that object, not in the dossier
            # definition. Try fetching it directly.
            f["source_definition_text"] = get_filter_definition_text(conn, f["source_id"], conn.project_id)

    _logger.info(
        "MicroStrategy extraction: dossier %s (%s) -- fetching %d visualizations",
        obj_name, obj_id, len(viz_index),
    )

    viz_responses = {}
    for ix in viz_index:
        try:
            viz_responses[ix["viz_key"]] = _get_instance(
                conn._session,
                f"{base}/api/v2/dossiers/{obj_id}/instances/{instance_id}/chapters/{ix['chapter_key']}/visualizations/{ix['viz_key']}",
            )
        except requests.exceptions.RequestException as e:
            viz_responses[ix["viz_key"]] = e

    lineage_by_viz_key: dict[str, dict] = {}
    sql_by_viz_key: dict[str, str] = {}
    object_cache: dict = {}
    join_edges_by_dataset: dict[str, set[tuple[str, str, str, str]]] = {}
    qd = conn._session.get(f"{base}/api/dossiers/{obj_id}/instances/{instance_id}/queryDetails", timeout=_REQUEST_TIMEOUT)
    if qd.status_code == 200:
        for ch in qd.json().get("chapters", []) or []:
            for vz in ch.get("visualizations", []) or []:
                text = vz.get("queryDetails", "")
                sql_by_viz_key[vz.get("key")] = text
                lineage_by_viz_key[vz.get("key")] = parse_field_lineage(text)

    for ix in viz_index:
        entry = _new_viz_entry(ix)
        chapter_key = ix["chapter_key"]
        viz_key = ix["viz_key"]
        vr = viz_responses[viz_key]
        if isinstance(vr, Exception):
            entry["error"] = f"visualization fetch failed: {vr}"
        elif vr.status_code == 200:
            vr_json, compound_problem = flatten_compound_grid(vr.json())
            if compound_problem:
                entry["error"] = compound_problem
            grid = vr_json.get("definition", {}).get("grid", {}) or {}
            entry["attributes"], entry["metrics"] = parse_grid(grid)
            entry["units"] = parse_grid_units(grid)
            entry["sorts"] = parse_grid_sorts(grid)
            entry["thresholds"] = parse_grid_thresholds(grid)
            metrics_position = grid.get("metricsPosition") or {}
            entry["metrics_axis"] = metrics_position.get("axis")
            entry["metrics_index"] = metrics_position.get("index")
            entry["dataset_id"], entry["dataset_name"], entry["dataset_resolution"] = resolve_visualization_dataset(
                result["datasets"], sql_by_viz_key.get(viz_key, ""), [u["id"] for u in entry["units"]]
            )
            viz_lineage = lineage_by_viz_key.get(viz_key, {})
            sql_lineage, sql_funcs, sql_formulas, sql_edges = parse_warehouse_sql_lineage(sql_by_viz_key.get(viz_key, ""))
            if sql_lineage and not viz_lineage:
                viz_lineage = lineage_by_viz_key[viz_key] = sql_lineage
            if sql_edges and entry["dataset_id"]:
                join_edges_by_dataset.setdefault(entry["dataset_id"], set()).update(sql_edges)
            for a in entry["attributes"]:
                a["table"], a["column"] = lookup_field_lineage(viz_lineage, a.get("name", ""))
            _derive_date_part_attributes(conn, entry["attributes"], grid, sql_by_viz_key.get(viz_key, ""), viz_lineage, object_cache)
            for m in entry["metrics"]:
                m["table"], m["column"] = lookup_field_lineage(viz_lineage, m.get("name", ""))
            enrich_metric_formulas(entry["metrics"], sql_by_viz_key.get(viz_key, ""))
            for m in entry["metrics"]:
                func = lookup_field_lineage_fuzzy(sql_funcs, m.get("name", "")) if sql_funcs else None
                has_column = m.get("column") not in (None, "", NA_NOT_EXPOSED) and not str(m.get("column")).startswith("N/A")
                if func and has_column and (not m.get("formula") or str(m["formula"]).startswith("N/A")):
                    m["formula"] = f"{func}({m['column']})"
                sql_formula = lookup_field_lineage_fuzzy(sql_formulas, m.get("name", "")) if sql_formulas else None
                if sql_formula:
                    m["tableau_formula"], m["formula_tables"] = sql_formula[0], list(sql_formula[1])
                    simple = re.fullmatch(r"(SUM|AVG|MIN|MAX|COUNT)\(\[(\w+)\]\)", sql_formula[0])
                    distinct = re.fullmatch(r"COUNTD\(\[(\w+)\]\)", sql_formula[0])
                    if simple:
                        m["formula"] = f"{simple.group(1)}({simple.group(2)})"
                    elif distinct:
                        m["formula"] = f"COUNT(DISTINCT {distinct.group(1)})"
                    else:
                        m["formula"] = sql_formula[0]
            if not sql_formulas:
                _apply_cube_sql_formulas(entry["metrics"], parse_cube_sql_formulas(sql_by_viz_key.get(viz_key, "")))
            raw_rows = vr_json.get("data", {}).get("metricValues", {}).get("raw", []) or []
            if (ix.get("type") or "").lower() == "histogram":
                entry["chart_config"] = histogram_chart_config(entry["attributes"], entry["metrics"], raw_rows)
            _reconstruct_unresolved_derived_metrics(entry["metrics"], raw_rows)
            if entry["dataset_id"]:
                _reconstruct_via_dataset_metrics(
                    conn, entry["metrics"], raw_rows, [a["id"] for a in entry["attributes"] if a.get("id")],
                    result["datasets"][0]["id"], dataset_metrics_cache,
                )
                _reconstruct_via_indicator_attributes(
                    conn, entry["metrics"], raw_rows, result["datasets"][0]["id"], dataset_metrics_cache
                )
            for m in entry["metrics"]:
                if m.get("derived") and m.get("formula") == _EMBEDDED_DERIVED_METRIC_NOTE and m.get("id"):
                    filter_entry = filter_source_ids.get(m["id"])
                    if filter_entry is not None:
                        m["formula"] = _selector_support_value(filter_entry)
                        m["table"] = ""
                        m["column"] = ""
            for m in entry["metrics"]:
                if m.get("formula") == _EMBEDDED_DERIVED_METRIC_NOTE:
                    m["formula"] = ""
                if m.get("table") == _EMBEDDED_DERIVED_METRIC_NOTE:
                    m["table"] = ""
                if m.get("column") == _EMBEDDED_DERIVED_METRIC_NOTE:
                    m["column"] = ""
        else:
            entry["error"] = f"HTTP {vr.status_code}"
        result["visualizations"].append(entry)

    result["dataset_lineage"] = {}
    for entry in result["visualizations"]:
        if entry.get("dataset_id"):
            result["dataset_lineage"].setdefault(entry["dataset_id"], {}).update(
                lineage_by_viz_key.get(entry["viz_key"], {})
            )

    result["dataset_join_edges"] = {ds_id: sorted(edges) for ds_id, edges in join_edges_by_dataset.items()}

    result["dataset_custom_sql"] = {}
    for entry in result["visualizations"]:
        query = parse_custom_query_sql(sql_by_viz_key.get(entry["viz_key"], "")) if entry.get("dataset_id") else None
        if query:
            result["dataset_custom_sql"].setdefault(entry["dataset_id"], query)

    combined_lineage: dict[str, tuple[str, str]] = {}
    for lineage in result["dataset_lineage"].values():
        combined_lineage.update(lineage)
    for f in result["filters"]:
        table, column = lookup_field_lineage(combined_lineage, f.get("source_name") or "")
        f["source_table"] = table if table != NA_NOT_EXPOSED else ""
        f["source_column"] = column if column != NA_NOT_EXPOSED else ""

    _extract_layout(conn, definition, obj_id, result)
    return result
