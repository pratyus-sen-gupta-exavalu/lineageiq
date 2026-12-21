import re

import requests
from mstrio.connection import Connection

from .constants import _REQUEST_TIMEOUT

CUBE_SOURCE_UNSUPPORTED_REASON = (
    "MicroStrategy's Model Service refuses this cube's definition outright "
    "(\"The following types of Intelligent Cube are not supported: Query Builder, "
    "Freeform XQuery, and Data Import.\") and its definitions (GET /api/cubes/{id}, "
    "GET /api/v2/cubes/{id}) carry no query text. GET /api/v2/cubes/{id}/sqlView "
    "returned no single custom query for it either: it imports tables or a file "
    "rather than one query, or it is a live cube (\"Live Intelligent Cubes cannot "
    "be published\") that none of the scanned dossiers' generated SQL reads from."
)


def get_freeform_sql_tables(conn: Connection, project_id: str) -> list[dict]:
    base = conn.base_url.rstrip("/")
    r = conn._session.get(
        f"{base}/api/model/tables",
        params={"fields": "information,physicalTable,primaryDataSource"},
        headers={"X-MSTR-ProjectID": project_id},
        timeout=_REQUEST_TIMEOUT,
    )
    if r.status_code != 200:
        return []
    out = []
    for t in r.json().get("tables", []) or []:
        physical = t.get("physicalTable") or {}
        if physical.get("type") != "sql":
            continue
        info = t.get("information") or {}
        ds = t.get("primaryDataSource") or {}
        sql_text = physical.get("sqlStatement")
        out.append({
            "source_kind": "freeform_table",
            "object_id": info.get("objectId"),
            "object_name": info.get("name"),
            "sql_text": sql_text,
            "sql_available": bool(sql_text),
            "unavailable_reason": None if sql_text else "sqlStatement not populated by this endpoint for this table",
            "sql_origin": "model_service" if sql_text else None,
            "datasource_id": ds.get("objectId"),
            "datasource_name": ds.get("name"),
            "columns": _columns_from_physical_table(physical),
            "used_by": [],
        })
    return out


def _columns_from_physical_table(physical: dict) -> list[dict]:
    columns = []
    for c in physical.get("columns") or []:
        info = c.get("information") or {}
        data_type = (c.get("dataType") or {}).get("type")
        columns.append({
            "name": c.get("columnName") or info.get("name"),
            "data_type": data_type,
            "field_kind": "column",
        })
    return columns


def get_freeform_sql_report_table(conn: Connection, project_id: str, report_id: str) -> dict | None:
    base = conn.base_url.rstrip("/")
    r = conn._session.get(
        f"{base}/api/model/reports/{report_id}",
        params={"fields": "information,dataSource"},
        headers={"X-MSTR-ProjectID": project_id},
        timeout=_REQUEST_TIMEOUT,
    )
    if r.status_code != 200:
        return {
            "sql_available": False,
            "unavailable_reason": f"GET /api/model/reports/{{id}} failed with HTTP {r.status_code}",
            "columns": [],
        }
    data_source = (r.json().get("dataSource") or {})
    table_id = data_source.get("objectId")
    if not table_id:
        return {
            "sql_available": False,
            "unavailable_reason": "Report's Model Service definition carries no dataSource reference",
            "columns": [],
        }
    table_r = conn._session.get(
        f"{base}/api/model/tables/{table_id}",
        params={"fields": "information,physicalTable,primaryDataSource"},
        headers={"X-MSTR-ProjectID": project_id},
        timeout=_REQUEST_TIMEOUT,
    )
    if table_r.status_code != 200:
        return {
            "sql_available": False,
            "unavailable_reason": f"GET /api/model/tables/{{id}} for this report's dataSource failed with HTTP {table_r.status_code}",
            "columns": [],
        }
    physical = table_r.json().get("physicalTable") or {}
    ds = table_r.json().get("primaryDataSource") or {}
    sql_text = physical.get("sqlStatement")
    return {
        "table_id": table_id,
        "sql_text": sql_text,
        "sql_available": bool(sql_text),
        "unavailable_reason": None if sql_text else "This report's underlying table is not a freeform SQL physical table",
        "datasource_id": ds.get("objectId"),
        "datasource_name": ds.get("name"),
        "columns": _columns_from_physical_table(physical),
    }


def get_freeform_sql_reports(conn: Connection, project_id: str, reports_raw: list[dict]) -> list[dict]:
    out = []
    for r in reports_raw:
        if r.get("subtype") != 769:
            continue
        report_id, report_name = r.get("id"), r.get("name")
        table_info = get_freeform_sql_report_table(conn, project_id, report_id)
        out.append({
            "source_kind": "freeform_report",
            "object_id": report_id,
            "object_name": report_name,
            "sql_text": table_info.get("sql_text"),
            "sql_available": table_info.get("sql_available", False),
            "unavailable_reason": table_info.get("unavailable_reason"),
            "sql_origin": "model_service" if table_info.get("sql_text") else None,
            "datasource_id": table_info.get("datasource_id"),
            "datasource_name": table_info.get("datasource_name"),
            "columns": table_info.get("columns", []),
            "used_by": [{"object_type": "report", "object_id": report_id, "object_name": report_name}],
        })
    return out


def classify_cube_source(conn: Connection, project_id: str, cube_id: str, cube_name: str) -> dict | None:
    base = conn.base_url.rstrip("/")
    r = conn._session.get(
        f"{base}/api/model/cubes/{cube_id}",
        headers={"X-MSTR-ProjectID": project_id},
        timeout=_REQUEST_TIMEOUT,
    )
    if r.status_code == 200:
        d = r.json()
        table = d.get("table")
        if not table:
            return None
        physical = table.get("physicalTable") or {}
        if physical.get("type") != "sql":
            return None
        ds = table.get("primaryDataSource") or {}
        sql_text = physical.get("sqlStatement")
        return {
            "source_kind": "freeform_cube",
            "object_id": cube_id,
            "object_name": cube_name,
            "sql_text": sql_text,
            "sql_available": bool(sql_text),
            "unavailable_reason": None if sql_text else "sqlStatement not populated by this endpoint for this cube's table",
            "sql_origin": "model_service" if sql_text else None,
            "datasource_id": ds.get("objectId"),
            "datasource_name": ds.get("name"),
            "columns": _columns_from_physical_table(physical),
            "used_by": [{"object_type": "dataset", "object_id": cube_id, "object_name": cube_name}],
        }

    error_message = ""
    try:
        error_message = (r.json().get("errors") or [{}])[0].get("message", "")
    except ValueError:
        error_message = r.text[:200]

    if "not supported" in error_message.lower() and "Data Import" in error_message:
        sql_view = get_cube_sql_view(conn, project_id, cube_id)
        sql_text = custom_query_from_sql_view(sql_view)
        return {
            # The model's own table list: dossier field lineage only reaches the tables a dossier places fields from.
            "imported_tables": [] if sql_text else imported_tables_from_sql_view(sql_view),
            "source_kind": "unsupported_cube",
            "object_id": cube_id,
            "object_name": cube_name,
            "sql_text": sql_text,
            "sql_available": bool(sql_text),
            "unavailable_reason": None if sql_text else CUBE_SOURCE_UNSUPPORTED_REASON,
            "sql_origin": "cube_sql_view" if sql_text else None,
            "datasource_id": None,
            "datasource_name": None,
            "columns": _cube_field_catalog(conn, project_id, cube_id),
            "used_by": [{"object_type": "dataset", "object_id": cube_id, "object_name": cube_name}],
        }
    return None


# One table a Data Import cube imports as-is (no custom query), as
# GET /api/v2/cubes/{id}/sqlView prints it -- a multi-table cube
# (DimensionalModel) is a run of these, confirmed live:
#   select  "lob_dim"."lobid" AS "lobid", ... from  "public"."lob_dim"  AS "lob_dim"
_GENERATED_TABLE_IMPORT_RE = re.compile(
    r'select\s+(?:"[^"\n]+"\."[^"\n]+"\s+AS\s+"[^"\n]+"\s*,?\s*)+from\s+"[^"\n]+"(?:\."[^"\n]+")?\s+AS\s+"[^"\n]+"',
    re.IGNORECASE,
)


def get_cube_sql_view(conn: Connection, project_id: str, cube_id: str) -> str:
    """GET /api/v2/cubes/{id}/sqlView's text -- "" when unavailable (a live cube, which that endpoint refuses, or any error)."""
    base = conn.base_url.rstrip("/")
    try:
        r = conn._session.get(
            f"{base}/api/v2/cubes/{cube_id}/sqlView",
            headers={"X-MSTR-ProjectID": project_id},
            timeout=_REQUEST_TIMEOUT,
        )
    except requests.exceptions.RequestException:
        return ""
    return (r.json().get("sqlStatement") or "") if r.status_code == 200 else ""


def get_data_import_query(conn: Connection, project_id: str, cube_id: str) -> str | None:
    """
    A Data Import "Write a custom query" cube's own SQL, from
    GET /api/v2/cubes/{id}/sqlView -- None for a cube that imports tables
    (or a file) rather than one query, and for a live cube, which that
    endpoint refuses ("Live Intelligent Cubes cannot be published"; its query
    is recovered from a dossier's SQL instead, see apply_recovered_queries).
    """
    return custom_query_from_sql_view(get_cube_sql_view(conn, project_id, cube_id))


_IMPORTED_TABLE_RE = re.compile(r'\bfrom\s+(?:"[^"\n]+"\.)?"([^"\n]+)"\s+AS\s+"', re.IGNORECASE)


def imported_tables_from_sql_view(text: str) -> list[str]:
    """The tables a multi-table Data Import cube imports, in order -- one generated select per table (see _GENERATED_TABLE_IMPORT_RE)."""
    return list(dict.fromkeys(_IMPORTED_TABLE_RE.findall(text or "")))


def custom_query_from_sql_view(text: str) -> str | None:
    """The one custom query in a cube's sqlView text, or None (table/file imports, no SQL)."""
    text = (text or "").replace("\r\n", "\n")
    body = re.split(r"\n\[Analytical engine calculation steps:", text)[0]
    body = re.sub(r"^\s*\[DB Instance:[^\]\n]*\]", "", body).strip()
    if not re.match(r"(select|with)\b", body, re.IGNORECASE) or _GENERATED_TABLE_IMPORT_RE.search(body):
        return None
    return body


def _cube_field_catalog(conn: Connection, project_id: str, cube_id: str) -> list[dict]:
    base = conn.base_url.rstrip("/")
    r = conn._session.get(
        f"{base}/api/v2/cubes/{cube_id}",
        headers={"X-MSTR-ProjectID": project_id},
        timeout=_REQUEST_TIMEOUT,
    )
    if r.status_code != 200:
        return []
    available = r.json().get("definition", {}).get("availableObjects", {}) or {}
    columns = []
    for a in available.get("attributes", []) or []:
        forms = a.get("forms") or []
        data_type = forms[0].get("dataType") if forms else None
        columns.append({"name": a.get("name"), "data_type": data_type, "field_kind": "attribute"})
    for m in available.get("metrics", []) or []:
        columns.append({"name": m.get("name"), "data_type": m.get("dataType"), "field_kind": "metric"})
    return columns


def get_custom_sql_cubes(conn: Connection, project_id: str, cube_reports_raw: list[dict]) -> list[dict]:
    out = []
    for r in cube_reports_raw:
        entry = classify_cube_source(conn, project_id, r.get("id"), r.get("name"))
        if entry is not None:
            out.append(entry)
    return out


def apply_recovered_queries(entries: list[dict], queries_by_dataset: dict[str, str]) -> None:
    """
    Fills a Data Import cube's SQL from the custom query its dossiers'
    generated SQL reads (dossiers.extract_dossier_metadata's
    "dataset_custom_sql") -- the cube's own definition never carries it.
    """
    by_id = {(k or "").upper(): v for k, v in queries_by_dataset.items()}
    for entry in entries:
        query = by_id.get((entry.get("object_id") or "").upper())
        if entry["source_kind"] == "unsupported_cube" and not entry.get("sql_text") and query:
            entry["sql_text"], entry["sql_available"], entry["unavailable_reason"] = query, True, None
            entry["sql_origin"] = "dossier_generated_sql"


def extract_custom_sql(
    conn: Connection, project_id: str, reports_raw: list[dict], cube_subtypes: tuple[int, ...],
    queries_by_dataset: dict[str, str] | None = None,
) -> list[dict]:
    cube_reports_raw = [r for r in reports_raw if r.get("subtype") in cube_subtypes]
    entries = (
        get_freeform_sql_tables(conn, project_id)
        + get_freeform_sql_reports(conn, project_id, reports_raw)
        + get_custom_sql_cubes(conn, project_id, cube_reports_raw)
    )
    apply_recovered_queries(entries, queries_by_dataset or {})
    return entries
