from typing import Callable, Sequence
import logging

from mstrio.object_management.search_operations import full_search
from mstrio.types import ObjectTypes

from ..mstr_sheet_schema import DOSSIER_DETAIL_SHEETS, REPORT_DETAIL_SHEETS, SHEET_HEADERS

from .common import _get
from .constants import CUBE_SUBTYPES
from .custom_sql import extract_custom_sql
from .data_model import get_project_datasources, get_project_hierarchies
from .dossiers import extract_dossier_metadata
from .filters import _active_filters_summary
from .lifecycle import build_object_lifecycle_rows
from .reports import extract_report_metadata
from .rows import _lineage_suffix, _metric_summary, build_custom_sql_rows, build_data_model_catalog_rows, build_dataset_fields_rows, build_datasets_rows, build_datasources_rows, build_dossier_detail_rows, build_freeform_sql_rows, build_hierarchies_rows, build_report_content_rows, build_report_detail_rows, build_visualization_content_rows
from .session import get_connection


_logger = logging.getLogger(__name__)


def _rows_to_dicts(headers: list[str], rows: list[list]) -> list[dict]:
    return [dict(zip(headers, row)) for row in rows]


def _in_scope(obj, owner_prefix: str = "") -> bool:
    """True when a full_search() result is in scope: everything, or only objects whose owner name starts with
    `owner_prefix` (a way to skip stock / system-owned content). Applied before any per-object extraction call."""
    if not owner_prefix:
        return True
    owner = _get(obj, "owner", {})
    owner_name = owner.get("name", "") if isinstance(owner, dict) else str(owner or "")
    return owner_name.strip().lower().startswith(owner_prefix.strip().lower())


def extract_project_metadata(
    connection_config: dict, on_progress: Callable[[int, int], None] | None = None,
    scan_types: Sequence[str] | None = None, folder_id: str | None = None, owner_prefix: str = "",
) -> dict:
    """
    `scan_types`, when given, restricts the scan to a subset of
    {"reports", "dossiers"} (see app.schemas.report.ScanType) — the
    excluded type's full_search() call is skipped entirely, not just its
    per-object extraction, so deselecting one is a real time/API-call
    saving, not just a smaller result. None/empty means both, unchanged
    from before this parameter existed.

    `folder_id` limits the report/dossier searches to that folder and its subfolders.
    """
    wanted = set(scan_types) if scan_types else {"reports", "dossiers"}
    scope = {"root_id": folder_id, "include_subfolders": True} if folder_id else {}
    conn = get_connection(connection_config)
    try:
        project_id = conn.project_id
        project_name = conn.project_name

        reports_found = (
            full_search(conn, project=project_id, object_types=[ObjectTypes.REPORT_DEFINITION], **scope)
            if "reports" in wanted else []
        )
        dossiers_found = (
            full_search(conn, project=project_id, object_types=[ObjectTypes.DOCUMENT_DEFINITION], **scope)
            if "dossiers" in wanted else []
        )
        reports = [r for r in reports_found if _in_scope(r, owner_prefix)]
        dossiers = [d for d in dossiers_found if _in_scope(d, owner_prefix)]

        _logger.info(
            "MicroStrategy extraction: project %s (%s) -- %d/%d reports, %d/%d dossiers owned by a tenant user "
            "(the rest are MicroStrategy's own stock/system-owned content, skipped before extraction)",
            project_name, project_id, len(reports), len(reports_found), len(dossiers), len(dossiers_found),
        )

        total_objects = 2 * (len(reports) + len(dossiers))
        processed_objects = 0

        def _tick() -> None:
            nonlocal processed_objects
            processed_objects += 1
            if on_progress:
                on_progress(processed_objects, total_objects)

        reports_raw = [{"id": _get(r, "id"), "name": _get(r, "name"), "subtype": _get(r, "subtype"),
                        "owner": _get(r, "owner", {}),
                        "date_created": _get(r, "date_created", ""), "date_modified": _get(r, "date_modified", "")}
                       for r in reports]
        dossiers_raw = [{"id": _get(d, "id"), "name": _get(d, "name"), "owner": _get(d, "owner", {}),
                          "date_created": _get(d, "date_created", ""), "date_modified": _get(d, "date_modified", "")}
                         for d in dossiers]
        dossiers_raw_by_id = {d["id"]: d for d in dossiers_raw}

        dataset_metrics_cache: dict = {}

        reports_meta = []
        for i, r in enumerate(reports, start=1):
            obj_id, obj_name = _get(r, "id"), _get(r, "name")
            _logger.info("MicroStrategy extraction: report %d/%d -- %s (%s)", i, len(reports), obj_name, obj_id)
            try:
                reports_meta.append(
                    extract_report_metadata(conn, obj_id, obj_name, _get(r, "subtype"), dataset_metrics_cache)
                )
            except Exception as e:
                _logger.exception("MicroStrategy extraction: report %s (%s) failed", obj_name, obj_id)
                reports_meta.append({"id": obj_id, "name": obj_name, "attributes": [], "metrics": [],
                                      "prompts": [], "tables_accessed": "", "field_lineage": {},
                                      "dataset_id": "", "dataset_name": "",
                                      "vldb": "", "error": str(e), "is_freeform_sql": False})
            _tick()

        dossiers_meta = []
        for i, d in enumerate(dossiers, start=1):
            obj_id, obj_name = _get(d, "id"), _get(d, "name")
            _logger.info("MicroStrategy extraction: dossier %d/%d -- %s (%s)", i, len(dossiers), obj_name, obj_id)
            try:
                dossiers_meta.append(extract_dossier_metadata(conn, obj_id, obj_name, dataset_metrics_cache))
            except Exception as e:
                _logger.exception("MicroStrategy extraction: dossier %s (%s) failed", obj_name, obj_id)
                dossiers_meta.append({"id": obj_id, "name": obj_name, "datasets": [], "chapters": [],
                                       "visualizations": [], "filters": [], "dataset_lineage": {},
                                       "dataset_join_edges": {}, "error": str(e)})
            _tick()

        viz_content_rows = []
        for dos in dossiers_meta:
            if dos.get("error"):
                continue
            try:
                viz_content_rows.extend(
                    build_visualization_content_rows(conn, dossiers_raw_by_id.get(dos["id"], {}), dos)
                )
            except Exception as e:
                print(f"  Visualization Content FAILED for {dos['name']}: {e}")

        try:
            dossier_detail_rows = build_dossier_detail_rows([d for d in dossiers_meta if not d.get("error")])
        except Exception as e:
            print(f"  Dossier migration detail FAILED: {e}")
            dossier_detail_rows = {k: [] for k in DOSSIER_DETAIL_SHEETS}

        try:
            report_detail_rows = build_report_detail_rows([r for r in reports_meta if not r.get("error")])
        except Exception as e:
            print(f"  Report migration detail FAILED: {e}")
            report_detail_rows = {k: [] for k in REPORT_DETAIL_SHEETS}

        pixelperfect_meta = [dos["pixelperfect"] for dos in dossiers_meta if dos.get("pixelperfect")]
        pixelperfect_ids = {pp["id"].upper() for pp in pixelperfect_meta}

        cube_ids = {r["id"].upper() for r in reports_raw if r.get("subtype") in CUBE_SUBTYPES}
        real_reports_meta = [rep for rep in reports_meta if rep["id"].upper() not in cube_ids]

        try:
            report_content_rows = build_report_content_rows(conn, real_reports_meta + pixelperfect_meta)
        except Exception as e:
            print(f"  Report Content FAILED: {e}")
            report_content_rows = []

        object_cache: dict = {}
        try:
            datasets_rows = build_datasets_rows(conn, dossiers_meta, reports_meta, object_cache)
            dataset_fields_rows = build_dataset_fields_rows(dossiers_meta, reports_meta)
        except Exception as e:
            print(f"  Datasets/Dataset Fields FAILED: {e}")
            datasets_rows, dataset_fields_rows = [], []

        try:
            freeform_sql_rows = build_freeform_sql_rows(conn, reports_raw, reports_meta)
        except Exception as e:
            print(f"  Freeform SQL Reports FAILED: {e}")
            freeform_sql_rows = []

        # Cubes/freeform reports used as dossier datasets aren't in reports_raw on a
        # dossiers-only or folder-scoped scan; object_cache holds their subtypes
        # from build_datasets_rows above.
        custom_sql_candidates = list(reports_raw)
        seen_ids = {(r["id"] or "").upper() for r in reports_raw}
        for key, info in object_cache.items():
            if key not in seen_ids and (info.get("subtype") in CUBE_SUBTYPES or info.get("subtype") == 769):
                custom_sql_candidates.append({"id": info.get("id"), "name": info.get("name"), "subtype": info.get("subtype")})

        recovered_queries: dict[str, str] = {}
        for dos in dossiers_meta:
            for ds_id, query in (dos.get("dataset_custom_sql") or {}).items():
                recovered_queries.setdefault(ds_id, query)

        try:
            custom_sql_entries = extract_custom_sql(
                conn, project_id, custom_sql_candidates, CUBE_SUBTYPES, recovered_queries
            )
            custom_sql_rows = build_custom_sql_rows(conn, custom_sql_entries)
        except Exception as e:
            print(f"  Custom SQL FAILED: {e}")
            custom_sql_entries = []
            custom_sql_rows = {"custom_sql": [], "custom_sql_column": [], "custom_sql_usage": []}

        try:
            datasources_rows = build_datasources_rows(conn, get_project_datasources(conn, project_id))
        except Exception as e:
            print(f"  Datasources FAILED: {e}")
            datasources_rows = []

        try:
            hierarchies_rows = build_hierarchies_rows(conn, get_project_hierarchies(conn, project_id))
        except Exception as e:
            print(f"  Hierarchies FAILED: {e}")
            hierarchies_rows = []

        try:
            data_model_catalog_rows = build_data_model_catalog_rows(dossiers_meta, reports_meta, custom_sql_entries)
        except Exception as e:
            print(f"  Data Model Catalog FAILED: {e}")
            data_model_catalog_rows = {"data_model_table": [], "data_model_column": []}

        try:
            lifecycle_rows = build_object_lifecycle_rows(
                conn, reports_raw, dossiers_raw, dossiers_meta, pixelperfect_ids, on_object_done=_tick
            )
        except Exception as e:
            print(f"  Object Lifecycle FAILED: {e}")
            lifecycle_rows = []

        owner_by_id: dict[str, dict] = {(r["id"] or "").upper(): r["owner"] for r in reports_raw}
        for d in dossiers_raw:
            owner_by_id.setdefault((d["id"] or "").upper(), d["owner"])

        def _owner_cells(object_id: str) -> tuple[str, str]:
            owner = owner_by_id.get((object_id or "").upper()) or {}
            return owner.get("id") or "", owner.get("name") or ""

        reports_rows = []
        for rep in real_reports_meta + pixelperfect_meta:
            attrs = "; ".join(f"{a['name']}{_lineage_suffix(a['table'], a['column'])}" for a in rep["attributes"])
            metrics = "; ".join(_metric_summary(m) for m in rep["metrics"])
            prompts = "; ".join(rep["prompts"])
            owner_id, owner_name = _owner_cells(rep["id"])
            reports_rows.append([rep["id"], rep["name"], rep.get("source_type", "Report"), owner_id, owner_name,
                                  len(rep["attributes"]), attrs, len(rep["metrics"]),
                                  metrics, prompts, rep.get("filter", ""), rep.get("page_by", ""), rep["vldb"], rep["error"]])

        dossiers_rows = []
        for dos in dossiers_meta:
            datasets = "; ".join(ds["name"] for ds in dos["datasets"])
            total_fields = sum(ds["field_count"] for ds in dos["datasets"])
            active_filters = _active_filters_summary(dos.get("filters", []), len(dos["visualizations"]))
            owner_id, owner_name = _owner_cells(dos["id"])
            dossiers_rows.append([dos["id"], dos["name"], owner_id, owner_name, datasets, total_fields,
                                   len(dos["chapters"]), len(dos["visualizations"]), active_filters, dos["error"]])

        return {
            "project_id": project_id,
            "project_name": project_name,
            "reports": _rows_to_dicts(SHEET_HEADERS["reports"], reports_rows),
            "report_content": _rows_to_dicts(SHEET_HEADERS["report_content"], report_content_rows),
            "dossiers": _rows_to_dicts(SHEET_HEADERS["dossiers"], dossiers_rows),
            "dossier_visualization_content": _rows_to_dicts(
                SHEET_HEADERS["dossier_visualization_content"], viz_content_rows
            ),
            "datasets": _rows_to_dicts(SHEET_HEADERS["datasets"], datasets_rows),
            "dataset_fields": _rows_to_dicts(SHEET_HEADERS["dataset_fields"], dataset_fields_rows),
            "freeform_sql_reports": _rows_to_dicts(SHEET_HEADERS["freeform_sql_reports"], freeform_sql_rows),
            "object_lifecycle": _rows_to_dicts(SHEET_HEADERS["object_lifecycle"], lifecycle_rows),
            "datasources": _rows_to_dicts(SHEET_HEADERS["datasources"], datasources_rows),
            "hierarchies": _rows_to_dicts(SHEET_HEADERS["hierarchies"], hierarchies_rows),
            **{key: _rows_to_dicts(SHEET_HEADERS[key], rows) for key, rows in dossier_detail_rows.items()},
            **{key: _rows_to_dicts(SHEET_HEADERS[key], rows) for key, rows in report_detail_rows.items()},
            **{key: _rows_to_dicts(SHEET_HEADERS[key], rows) for key, rows in custom_sql_rows.items()},
            **{key: _rows_to_dicts(SHEET_HEADERS[key], rows) for key, rows in data_model_catalog_rows.items()},
        }
    finally:
        conn.close()
