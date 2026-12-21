import base64
import re

from mstrio.connection import Connection

from .common import _get
from .constants import CUBE_SUBTYPES, NA_NOT_EXPOSED
from .filters import _active_filters_summary, _filter_is_active, _selector_support_value
from .session import get_object_info, get_project_tenant_id, resolve_dataset_project
from .sql_lineage import _normalize_field_name, lookup_field_lineage


def _lineage_suffix(table: str, column: str) -> str:
    return f" [{table}.{column}]" if table else ""


def _formula_suffix(formula: str) -> str:
    return f" [{formula}]" if formula else ""


def _metric_summary(m: dict) -> str:
    name = m["name"]
    derived_tag = " [derived]" if m["derived"] else ""
    formula = m.get("formula", "")
    table, column = m.get("table"), m.get("column")
    return f"{name}{derived_tag}{_lineage_suffix(table, column)}{_formula_suffix(formula)}"


def field_type_label(entry_type: str, derived: bool, confirmed: bool = True) -> str:
    if entry_type == "metric":
        label = "Metric [derived]" if derived else "Metric"
    elif entry_type == "attribute":
        label = "Attribute"
    else:
        label = entry_type or "Unknown"
    if not confirmed:
        label += " (declared on dataset — placement on layout not confirmed)"
    return label


def _number_format_lookup(units: list[dict]) -> dict[str, str]:
    return {
        (u["id"] or "").upper(): u["number_format"]
        for u in units or []
        if u.get("id") and u.get("number_format")
    }


def _sort_lookup(sorts: list[dict]) -> dict[str, str]:
    out: dict[str, list[str]] = {}
    for s in sorts or []:
        oid = (s.get("object_id") or "").upper()
        if not oid:
            continue
        direction = "Descending" if (s.get("order") or "").lower().startswith("desc") else "Ascending"
        out.setdefault(oid, []).append(direction)
    return {oid: "; ".join(dict.fromkeys(directions)) for oid, directions in out.items()}


def _threshold_summary(thresholds: list[dict]) -> str:
    parts = []
    for t in thresholds or []:
        name = t.get("name") or "Threshold"
        condition = t.get("condition") or ""
        color = t.get("background_color") or ""
        bit = f"{name} ({condition})" if condition else name
        if color:
            bit += f" [{color}]"
        parts.append(bit)
    return "; ".join(parts)


def build_visualization_content_rows(conn: Connection, dossier_raw: dict, dossier_meta: dict) -> list:
    project_id, project_name = conn.project_id, conn.project_name
    owner = _get(dossier_raw, "owner", {})
    owner_id = owner.get("id", "") if isinstance(owner, dict) else ""
    owner_name = owner.get("name", "") if isinstance(owner, dict) else str(owner)

    datasets = dossier_meta.get("datasets", [])
    if len(datasets) == 1:
        default_ds_id, default_ds_name = datasets[0]["id"], datasets[0]["name"]
    elif len(datasets) == 0:
        default_ds_id = default_ds_name = "N/A — dossier has no datasets"
    else:
        default_ds_id = default_ds_name = (
            f"ambiguous — dossier has {len(datasets)} datasets and this visualization's own dataset could not be resolved"
        )

    filters = dossier_meta.get("filters", [])
    viz_total = len(dossier_meta.get("visualizations", []))

    rows = []
    for vz in dossier_meta.get("visualizations", []):
        ds_id = vz.get("dataset_id") or default_ds_id
        ds_name = vz.get("dataset_name") or default_ds_name
        fields = [("attribute", a) for a in vz["attributes"]] + [("metric", m) for m in vz["metrics"]]

        number_format_by_id = _number_format_lookup(vz.get("units", []))
        sort_by_id = _sort_lookup(vz.get("sorts", []))
        threshold_summary = _threshold_summary(vz.get("thresholds", []))
        active_filters = _active_filters_summary(filters, viz_total, vz["viz_key"])

        if not fields:
            rows.append([
                project_id, project_name, dossier_meta["id"], dossier_meta["name"],
                owner_id, owner_name,
                vz["chapter_key"], vz["chapter"], vz["page_key"], vz["page"],
                vz["viz_key"], vz["name"], vz["type"],
                "", "", "N/A — no objects bound to this visualization",
                ds_id, ds_name,
                NA_NOT_EXPOSED, NA_NOT_EXPOSED, NA_NOT_EXPOSED,
                "", "", threshold_summary,
                active_filters,
                vz["error"],
            ])
            continue

        for kind, f in fields:
            field_id = (f.get("id") or "").upper()
            rows.append([
                project_id, project_name, dossier_meta["id"], dossier_meta["name"],
                owner_id, owner_name,
                vz["chapter_key"], vz["chapter"], vz["page_key"], vz["page"],
                vz["viz_key"], vz["name"], vz["type"],
                f.get("id"), f.get("name"), field_type_label(kind, f.get("derived", False)),
                ds_id, ds_name,
                f.get("table", NA_NOT_EXPOSED), f.get("column", NA_NOT_EXPOSED),
                f.get("formula", NA_NOT_EXPOSED),
                number_format_by_id.get(field_id, ""), sort_by_id.get(field_id, ""), threshold_summary,
                active_filters,
                vz["error"],
            ])
    return rows


def _append_layout_rows(out: dict[str, list], dos: dict) -> None:
    """dossier_layout_status / _canvases / _layout_items / _format_records rows for one dossier (see dossier_layout)."""
    status = dos.get("layout_status")
    if not status:
        return
    out["dossier_layout_status"].append([dos["id"], status, dos.get("layout_error") or ""])
    layout = dos.get("layout")
    if status != "ok" or not layout:
        return
    for c in layout["canvases"]:
        out["dossier_canvases"].append([
            dos["id"], c["canvas_key"], c["layout_kind"], c["canvas_kind"], c["chapter_key"], c["page_key"],
            c["panel_key"], c["width_px"], c["height_px"], c["size_type"], c["size_setting"], c["layout_raw"],
        ])
    for ordinal, it in enumerate(layout["items"]):
        out["dossier_layout_items"].append([
            dos["id"], it["key"], it["item_type"], it["item_subtype"], it["name"], it["chapter_key"], it["page_key"],
            it["panel_stack_key"], it["panel_key"], it.get("parent_key"), it.get("canvas_key"), it["layout_kind"],
            it.get("x_px"), it.get("y_px"), it.get("w_px"), it.get("h_px"),
            it.get("x_pct"), it.get("y_pct"), it.get("w_pct"), it.get("h_pct"),
            it.get("rel_left_pct"), it.get("rel_top_pct"), it.get("rel_width_pct"), it.get("rel_height_pct"),
            it.get("z_index"), it.get("hidden_code"), it.get("layout_weight"),
            it.get("flow_row"), it.get("flow_col"), ordinal, it.get("properties"),
            base64.b64encode(it["image_data"]).decode("ascii") if it.get("image_data") else None,
        ])
    for r in layout["format_records"]:
        out["dossier_format_records"].append([
            dos["id"], r["ordinal"], r["style_name"], r["viewer_class"], r["family"], r["visualization_key"],
            r["match_basis"], r.get("chart_shape"), r.get("chart_subtype"), r.get("map_style"), r.get("font_family"),
            r.get("label_font_size"), r.get("label_font_color"), r.get("label_font_bold"),
            r.get("value_font_size"), r.get("value_font_color"), r.get("data_label_font_size"),
            r.get("data_label_font_color"), r.get("background_color"), r.get("show_legend"),
            r.get("legend_position"), r["props"],
        ])


def build_dossier_detail_rows(dossiers_meta: list) -> dict[str, list]:
    out: dict[str, list] = {
        "dossier_visualizations": [], "dossier_visualization_units": [], "dossier_visualization_sorts": [],
        "dossier_visualization_thresholds": [], "dossier_filters": [], "dossier_filter_options": [],
        "dossier_filter_option_fetch_failures": [],
        "dossier_metric_formulas": [], "dossier_dataset_joins": [],
        "dossier_layout_status": [], "dossier_canvases": [], "dossier_layout_items": [], "dossier_format_records": [],
    }
    for dos in dossiers_meta:
        if dos.get("pixelperfect"):
            continue
        _append_layout_rows(out, dos)
        viz_name_by_key = {vz["viz_key"]: vz["name"] for vz in dos.get("visualizations", []) if vz.get("viz_key")}
        for vz in dos.get("visualizations", []):
            out["dossier_visualizations"].append([
                dos["id"], vz["viz_key"], vz.get("page_ordinal"), vz.get("viz_ordinal"),
                vz.get("panel_stack_key"), vz.get("panel_stack_name"), vz.get("panel_key"), vz.get("panel_name"),
                vz.get("dataset_id"), vz.get("dataset_name"), vz.get("dataset_resolution"),
                vz.get("metrics_axis"), vz.get("metrics_index"), vz.get("chart_config"),
            ])
            for ordinal, u in enumerate(vz.get("units", [])):
                out["dossier_visualization_units"].append([
                    dos["id"], vz["viz_key"], u["id"], u["name"], u["type"], u["axis"], u["position"],
                    u["data_type"], u["number_format"], u["number_format_category"], u["decimal_places"], ordinal,
                ])
            for ordinal, s in enumerate(vz.get("sorts", [])):
                out["dossier_visualization_sorts"].append([
                    dos["id"], vz["viz_key"], s["axis"], s["type"], s["object_id"], s["object_name"],
                    s["form_name"], s["order"], ordinal,
                ])
            for m in vz.get("metrics", []):
                simple = re.fullmatch(r"(SUM|AVG|MIN|MAX|COUNT|COUNTD)\(\[\w+\]\)", m.get("tableau_formula") or "")
                if m.get("tableau_formula") and m.get("id") and not simple:
                    out["dossier_metric_formulas"].append([
                        dos["id"], m["id"], m.get("name"), m["tableau_formula"], m.get("formula_tables") or [],
                    ])
            for ordinal, t in enumerate(vz.get("thresholds", [])):
                out["dossier_visualization_thresholds"].append([
                    dos["id"], vz["viz_key"], t["id"], t["name"], t["type"], t["condition"],
                    t["background_color"], t["format"], ordinal,
                ])
        for ordinal, f in enumerate(dos.get("filters", [])):
            applies_to = ", ".join(
                f"{viz_name_by_key[t]} ({t})" if t in viz_name_by_key else t
                for t in (f.get("targets") or [])
            )
            fetch_ok = f.get("available_elements_fetch_ok", True)
            elements = f.get("available_elements") or [] if fetch_ok else []
            available_options = ", ".join(el.get("name") for el in elements if el.get("name"))
            out["dossier_filters"].append([
                dos["id"], f["key"], f["scope"], f["chapter_key"], f["page_key"], f["name"], f["selector_type"],
                f["display_style"], f["source_id"], f["source_name"], f["source_type"],
                f.get("source_table", ""), f.get("source_column", ""), f["multi_select"],
                f["has_all_option"], f["selection_status"], f["selected_elements"], f["targets"], ordinal, f["raw"],
                _filter_is_active(f), _selector_support_value(f), applies_to, dos.get("name"), available_options,
                f.get("source_data_type"), f.get("control_type"),
            ])
            if fetch_ok:
                for opt_ordinal, el in enumerate(elements):
                    out["dossier_filter_options"].append([
                        dos["id"], f["key"], el.get("id"), el.get("name"), opt_ordinal,
                    ])
            else:
                out["dossier_filter_option_fetch_failures"].append([dos["id"], f["key"]])
        dataset_name_by_id = {ds["id"]: ds["name"] for ds in dos.get("datasets", []) if ds.get("id")}
        for dataset_id, edges in (dos.get("dataset_join_edges") or {}).items():
            dataset_name = dataset_name_by_id.get(dataset_id, "")
            for table_a, column_a, table_b, column_b in edges:
                out["dossier_dataset_joins"].append(
                    [dos["id"], dataset_id, dataset_name, table_a, column_a, table_b, column_b]
                )
    return out


def build_report_detail_rows(reports_meta: list) -> dict[str, list]:
    out: dict[str, list] = {"report_units": [], "report_sorts": [], "report_thresholds": []}
    for rep in reports_meta:
        if rep.get("error"):
            continue
        for ordinal, u in enumerate(rep.get("units", [])):
            out["report_units"].append([
                rep["id"], u["id"], u["name"], u["type"], u["axis"], u["position"],
                u["data_type"], u["number_format"], u["number_format_category"], u["decimal_places"], ordinal,
            ])
        for ordinal, s in enumerate(rep.get("sorts", [])):
            out["report_sorts"].append([
                rep["id"], s["axis"], s["type"], s["object_id"], s["object_name"], s["form_name"], s["order"], ordinal,
            ])
        for ordinal, t in enumerate(rep.get("thresholds", [])):
            out["report_thresholds"].append([
                rep["id"], t["id"], t["name"], t["type"], t["condition"], t["background_color"], t["format"], ordinal,
            ])
    return out


def build_report_content_rows(conn: Connection, reports_meta: list) -> list:
    project_id, project_name = conn.project_id, conn.project_name
    rows = []
    for rep in reports_meta:
        source_type = rep.get("source_type", "Report")
        ds_id = rep.get("dataset_id") or "N/A — report has no resolvable dataset"
        ds_name = rep.get("dataset_name") or "N/A — report has no resolvable dataset"
        page_by_fields = [("Page-By", pb) for pb in rep.get("page_by_fields", [])]
        fields = [("attribute", a) for a in rep["attributes"]] + [("metric", m) for m in rep["metrics"]] + page_by_fields

        report_filter = rep.get("filter", "")
        report_page_by = rep.get("page_by", "")

        number_format_by_id = _number_format_lookup(rep.get("units", []))
        sort_by_id = _sort_lookup(rep.get("sorts", []))
        threshold_summary = _threshold_summary(rep.get("thresholds", []))

        if not fields:
            rows.append([
                project_id, project_name, rep["id"], rep["name"], source_type,
                "", "", "N/A — no objects bound to this report",
                ds_id, ds_name, NA_NOT_EXPOSED, NA_NOT_EXPOSED, NA_NOT_EXPOSED,
                "", "", threshold_summary,
                report_filter, report_page_by,
                rep["error"],
            ])
            continue

        for kind, f in fields:
            field_id = (f.get("id") or "").upper()
            rows.append([
                project_id, project_name, rep["id"], rep["name"], source_type,
                f.get("id"), f.get("name"),
                field_type_label(kind, f.get("derived", False), f.get("placement_confirmed", True)),
                ds_id, ds_name,
                f.get("table", NA_NOT_EXPOSED), f.get("column", NA_NOT_EXPOSED),
                f.get("formula", NA_NOT_EXPOSED),
                number_format_by_id.get(field_id, ""), sort_by_id.get(field_id, ""), threshold_summary,
                report_filter, report_page_by,
                rep["error"],
            ])
    return rows


def build_datasets_rows(conn: Connection, dossiers_meta: list, reports_meta: list, object_cache: dict) -> list:
    by_id = {}
    for dos in dossiers_meta:
        for ds in dos.get("datasets", []):
            key = (ds.get("id") or "").upper()
            entry = by_id.setdefault(key, {
                "id": ds["id"], "name": ds["name"], "field_count": ds["field_count"],
                "dossiers": [], "reports": [],
            })
            entry["dossiers"].append(dos["name"])
    for rep in reports_meta:
        if not rep.get("dataset_id"):
            continue
        key = rep["dataset_id"].upper()
        entry = by_id.setdefault(key, {
            "id": rep["dataset_id"], "name": rep.get("dataset_name", ""),
            "field_count": 0, "dossiers": [], "reports": [],
        })
        entry["reports"].append(rep["name"])

    project_tenant_id = get_project_tenant_id(conn)

    rows = []
    for key, ds in by_id.items():
        obj_info = get_object_info(conn, ds["id"], 3, object_cache)
        failed = bool(obj_info.get("__error__"))
        created = obj_info.get("dateCreated", "N/A — dataset object lookup failed" if failed else "")
        updated = obj_info.get("dateModified", "N/A — dataset object lookup failed" if failed else "")
        project_id, project_name = resolve_dataset_project(conn, obj_info, project_tenant_id)
        owner = obj_info.get("owner") or {}
        owner_id, owner_name = owner.get("id") or "", owner.get("name") or ""

        subtype = obj_info.get("subtype")
        if subtype == 768:
            extract_analog = "No (live/normal report grid — approx., see Overview)"
        elif subtype in CUBE_SUBTYPES:
            extract_analog = "Yes (Intelligent-Cube-backed — approx., see Overview)"
        elif subtype is None:
            extract_analog = "N/A — dataset object lookup failed"
        else:
            extract_analog = f"Unknown (subtype {subtype} — approx., see Overview)"

        dossiers = sorted(set(ds["dossiers"]))
        reports = sorted(set(ds["reports"]))
        used_by = [f"{n} (Report)" for n in reports] + [f"{n} (Dossier)" for n in dossiers]
        rows.append([
            ds["id"], ds["name"], owner_id, owner_name, created, updated, project_id, project_name,
            extract_analog, ds["field_count"],
            len(reports), len(dossiers), len(used_by), "; ".join(used_by),
        ])
    return rows


def build_dataset_fields_rows(dossiers_meta: list, reports_meta: list) -> list:
    datasets_by_id = {}
    for dos in dossiers_meta:
        for ds in dos.get("datasets", []):
            key = (ds.get("id") or "").upper()
            datasets_by_id.setdefault(key, {
                "id": ds["id"], "name": ds["name"], "available_objects": ds["available_objects"],
            })

    usage_by_field_id = {}
    for dos in dossiers_meta:
        for vz in dos.get("visualizations", []):
            for f in vz["attributes"] + vz["metrics"]:
                fid = (f.get("id") or "").upper()
                usage_by_field_id.setdefault(fid, []).append(
                    f"{dos['name']} > {vz['chapter']} > {vz['name']} (Dossier)"
                )
    for rep in reports_meta:
        for f in rep["attributes"] + rep["metrics"]:
            fid = (f.get("id") or "").upper()
            usage_by_field_id.setdefault(fid, []).append(f"{rep['name']} (Report)")

    dataset_lineage_by_id: dict[str, dict] = {}
    dataset_terms_by_id: dict[str, list] = {}
    for dos in dossiers_meta:
        for ds_id, lineage in (dos.get("dataset_lineage") or {}).items():
            dataset_lineage_by_id.setdefault(ds_id.upper(), {}).update(lineage)
        for vz in dos.get("visualizations", []):
            viz_ds_id = vz.get("dataset_id")
            if not viz_ds_id and len(dos.get("datasets", [])) == 1:
                viz_ds_id = dos["datasets"][0]["id"]
            if not viz_ds_id:
                continue
            for m in vz["metrics"]:
                if m.get("formula") and m["formula"] != NA_NOT_EXPOSED:
                    dataset_terms_by_id.setdefault(viz_ds_id.upper(), {})[_normalize_field_name(m["name"])] = m["formula"]
    for rep in reports_meta:
        if rep.get("dataset_id") and rep.get("field_lineage"):
            dataset_lineage_by_id.setdefault(rep["dataset_id"].upper(), {}).update(rep["field_lineage"])
        if rep.get("dataset_id"):
            for m in rep["metrics"]:
                if m.get("formula") and m["formula"] != NA_NOT_EXPOSED:
                    dataset_terms_by_id.setdefault(rep["dataset_id"].upper(), {})[_normalize_field_name(m["name"])] = m["formula"]

    rows = []
    for key, ds in datasets_by_id.items():
        ds_lineage = dataset_lineage_by_id.get(key, {})
        ds_terms = dataset_terms_by_id.get(key, {})
        for f in ds["available_objects"]:
            fid_upper = (f.get("id") or "").upper()
            usages = usage_by_field_id.get(fid_upper, [])
            table, column = lookup_field_lineage(ds_lineage, f.get("name", ""))
            formula = ds_terms.get(_normalize_field_name(f.get("name", "")), NA_NOT_EXPOSED)
            if formula == NA_NOT_EXPOSED and (f.get("name") or "").lower().startswith("row count"):
                formula = "COUNT(*)"
            rows.append([
                ds["id"], ds["name"],
                f.get("id"), f.get("name"), field_type_label(f.get("type"), f.get("derived", False)),
                formula, table, column,
                "Y" if usages else "N",
                "; ".join(usages),
            ])
    return rows


def build_freeform_sql_rows(conn: Connection, reports_raw: list, reports_meta: list) -> list:
    meta_by_id = {r["id"].upper(): r for r in reports_meta}
    rows = []
    for r in reports_raw:
        meta = meta_by_id.get(r["id"].upper())
        if meta and meta.get("is_freeform_sql"):
            rows.append([
                conn.project_id, conn.project_name, r["id"], r["name"],
                r["id"], r["name"],
                "N/A — raw SQL text endpoint not identified/confirmed in this environment",
            ])
    return rows


def build_custom_sql_rows(conn: Connection, custom_sql_entries: list[dict]) -> dict[str, list]:
    custom_sql_rows, column_rows, usage_rows = [], [], []
    for entry in custom_sql_entries:
        custom_sql_rows.append([
            conn.project_id, conn.project_name, entry["object_id"], entry["object_name"],
            entry["source_kind"], entry["sql_available"], entry.get("sql_text"),
            entry.get("unavailable_reason"), entry.get("datasource_id"), entry.get("datasource_name"),
            "extracted", entry.get("sql_origin"),
        ])
        for ordinal, col in enumerate(entry.get("columns") or []):
            column_rows.append([
                entry["object_id"], col.get("name"), col.get("data_type"), col.get("field_kind"), ordinal,
            ])
        for usage in entry.get("used_by") or []:
            usage_rows.append([
                entry["object_id"], usage.get("object_type"), usage.get("object_id"), usage.get("object_name"),
            ])
    return {
        "custom_sql": custom_sql_rows,
        "custom_sql_column": column_rows,
        "custom_sql_usage": usage_rows,
    }


def build_datasources_rows(conn: Connection, datasources: list[dict]) -> list:
    return [
        [
            conn.project_id, conn.project_name, ds.get("object_id"), ds.get("object_name"),
            ds.get("db_type"), ds.get("db_version"), ds.get("dbms_name"),
            ds.get("connection_id"), ds.get("connection_name"),
        ]
        for ds in datasources
    ]


def build_hierarchies_rows(conn: Connection, hierarchies: list[dict]) -> list:
    return [
        [conn.project_id, conn.project_name, h.get("object_id"), h.get("object_name")]
        for h in hierarchies
    ]


def build_data_model_catalog_rows(
    dossiers_meta: list, reports_meta: list, custom_sql_entries: list[dict]
) -> dict[str, list]:
    dataset_lineage_by_id: dict[str, dict] = {}
    dataset_name_by_id: dict[str, str] = {}
    for dos in dossiers_meta:
        for ds_id, lineage in (dos.get("dataset_lineage") or {}).items():
            dataset_lineage_by_id.setdefault(ds_id.upper(), {}).update(lineage)
        for ds in dos.get("datasets", []):
            if ds.get("id"):
                dataset_name_by_id.setdefault(ds["id"].upper(), ds.get("name") or "")
    for rep in reports_meta:
        if rep.get("dataset_id") and rep.get("field_lineage"):
            dataset_lineage_by_id.setdefault(rep["dataset_id"].upper(), {}).update(rep["field_lineage"])
        if rep.get("dataset_id"):
            dataset_name_by_id.setdefault(rep["dataset_id"].upper(), rep.get("dataset_name") or "")

    field_catalog_by_dataset: dict[str, dict[str, dict]] = {}
    for entry in custom_sql_entries:
        if entry.get("source_kind") not in ("unsupported_cube", "freeform_cube"):
            continue
        dataset_id = (entry.get("object_id") or "").upper()
        by_name = field_catalog_by_dataset.setdefault(dataset_id, {})
        for col in entry.get("columns") or []:
            name = col.get("name")
            if name:
                by_name[_normalize_field_name(name)] = col

    table_rows, seen_tables = [], set()
    column_rows, seen_columns = [], set()
    for entry in custom_sql_entries:
        dataset_id = (entry.get("object_id") or "").upper()
        for table in entry.get("imported_tables") or []:
            if (dataset_id, table) not in seen_tables:
                seen_tables.add((dataset_id, table))
                table_rows.append([dataset_id, dataset_name_by_id.get(dataset_id) or entry.get("object_name") or "", table])
    for dataset_id, lineage in dataset_lineage_by_id.items():
        dataset_name = dataset_name_by_id.get(dataset_id, "")
        field_catalog = field_catalog_by_dataset.get(dataset_id, {})
        for normalized_name, (table, column) in lineage.items():
            if not table or not column:
                continue
            table_key = (dataset_id, table)
            if table_key not in seen_tables:
                seen_tables.add(table_key)
                table_rows.append([dataset_id, dataset_name, table])
            column_key = (dataset_id, table, column)
            if column_key in seen_columns:
                continue
            seen_columns.add(column_key)
            field = field_catalog.get(normalized_name)
            column_rows.append([
                dataset_id, dataset_name, table, column,
                field.get("data_type") if field else None,
                field.get("field_kind") if field else None,
            ])
    return {"data_model_table": table_rows, "data_model_column": column_rows}
