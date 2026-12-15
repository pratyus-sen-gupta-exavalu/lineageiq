"""
Power BI metadata extraction — counterpart to tableau_extractor.py /
tableau_discovery.py, built on the same connection approach as the POC
(poc/powerbi/publish_report.py): an msal access token for the Power BI
REST API scope, then plain `requests` calls against /v1.0/myorg.

One difference from the POC: it signs in with an Azure AD service
principal (ConfidentialClientApplication, client credentials) instead of
the interactive device-code flow, because extraction runs as a background
task with nobody there to enter a code. The service principal must be
allowed to use Power BI APIs (tenant setting) and be a member of every
workspace it should read.

Only non-admin, workspace-scoped endpoints are used, so no Power BI admin
rights or Premium capacity are needed. The semantic model (tables/columns/
measures) comes from DAX INFO.VIEW.* functions via executeQueries; push
datasets fall back to their /tables endpoint. executeQueries never returns
DAX/M expressions, so each model's TMDL definition (Fabric getDefinition,
needs write permission on the model, not admin) fills measure/calculated
column/calculated table DAX and M sources. Visuals and the fields they use
come from each report's exported definition (powerbi_report_definition.py).
The admin scanner API is tried last for anything still missing; without
admin rights (or write permission for TMDL) a step is recorded as unavailable.

Deliberately synchronous — callers run it via asyncio.to_thread, same as
the Tableau/MicroStrategy extractors.
"""
import base64
import json
import re
import textwrap
import traceback
import threading
import time
from typing import Callable
from urllib.parse import urlparse

import msal
import requests

from .powerbi_report_definition import parse_definition_parts, parse_pbix

API = "https://api.powerbi.com/v1.0/myorg"
FABRIC_API = "https://api.fabric.microsoft.com/v1"  # accepts the same Power BI-scoped token
TMDL_SOURCE = "TMDL (getDefinition)"
SCOPES = ["https://analysis.windows.net/powerbi/api/.default"]
_REQUEST_TIMEOUT = (10, 120)
_GET_RETRY_STATUSES = {429, 500, 502, 503, 504}
_MAX_REQUEST_ATTEMPTS = 4
POC_CLIENT_ID = "ea0616ba-638b-4df5-95b9-636659ae5121"

# Each INFO.VIEW query -> (metadata key, {source column: our header}).
_MODEL_QUERIES = {
    "INFO.VIEW.TABLES()": ("dataset_tables", {
        "Name": "Table Name", "IsHidden": "Is Hidden", "StorageMode": "Storage Mode", "Expression": "Expression",
    }),
    "INFO.VIEW.COLUMNS()": ("dataset_columns", {
        "Table": "Table Name", "Name": "Column Name", "DataType": "Data Type", "IsHidden": "Is Hidden",
        "Expression": "Expression", "SourceColumn": "Source Column", "FormatString": "Format String",
    }),
    "INFO.VIEW.MEASURES()": ("dataset_measures", {
        "Table": "Table Name", "Name": "Measure Name", "Expression": "Expression",
        "FormatString": "Format String", "IsHidden": "Is Hidden",
    }),
}
_RELATIONSHIP_COLUMNS = {
    "Name": "Relationship Name", "FromTable": "From Table", "FromColumn": "From Column",
    "FromCardinality": "From Cardinality", "ToTable": "To Table", "ToColumn": "To Column",
    "ToCardinality": "To Cardinality", "IsActive": "Is Active", "CrossFilteringBehavior": "Cross Filtering",
}

# Every sheet extract_workspace_metadata returns, in display order.
SHEETS = (
    "models", "reports", "report_pages", "visuals", "visual_sorts", "visual_formatting", "visual_conditional_formats",
    "field_usage", "report_measures", "lineage",
    "dashboards", "dashboard_tiles", "datasets", "dataset_datasources", "dataset_roles", "dataset_tables", "table_sources",
    "dataset_columns", "dataset_measures", "dataset_hierarchies", "dataset_relationships", "dataset_expressions",
    "expression_references",
    "extraction_status", "errors",
)

# 'Table'[Column], Table[Column] or a bare [Measure] inside a DAX expression.
_DAX_REF = re.compile(r"(?:'((?:[^']|'')+)'|\b([A-Za-z_][\w]*))?\[([^\]]+)\]")
# String literals are skipped so a "[x]" inside quotes isn't read as a reference.
_DAX_STRING = re.compile(r'"(?:[^"]|"")*"')
_M_FUNCTION = re.compile(r"\b((?:Sql|Snowflake|Oracle|PostgreSQL|MySQL|Odbc|OleDb|AnalysisServices|Databricks|"
                         r"GoogleBigQuery|AmazonRedshift|Teradata|Sybase|DB2|Web|SharePoint|Excel|Csv|Json|File|"
                         r"Folder|Lakehouse|Fabric|PowerPlatform|Salesforce|AzureStorage)\.[A-Za-z]+)\s*\(([^)]*)\)")
_M_NAV = re.compile(r'\b(Schema|Item|Name|Database)\s*=\s*"([^"]*)"')
_M_STRING = re.compile(r'"((?:[^"]|"")*)"')
_M_KIND = re.compile(r'\bName\s*=\s*"([^"]*)"\s*,\s*Kind\s*=\s*"([^"]*)"')
# Custom SQL: Value.NativeQuery(Source, "<sql>", ...) or Sql.Database(srv, db, [Query = "<sql>"]).
_M_NATIVE_SQL = re.compile(r'Value\.NativeQuery\s*\(\s*[^,]+,\s*"((?:[^"]|"")*)"|\bQuery\s*=\s*"((?:[^"]|"")*)"')
_M_ESCAPES = {"#(lf)": "\n", "#(cr)": "", "#(tab)": "\t", "#(#)": "#"}
# A TMDL object line: `measure 'Name' = expr`, `column Name`, `partition P = m`, `source =`.
_TMDL_DECL = re.compile(r"^(table|measure|column|partition|source|hierarchy|level)\b\s*('(?:[^']|'')*'|[^=\s]*)\s*(?:=\s*(.*))?$")


def device_code_token(tenant_id: str = "organizations") -> str:
    """
    Interactive sign-in, exactly as poc/powerbi/publish_report.py does it:
    Microsoft's first-party "Power BI PowerShell" public client, so no app
    registration or admin consent is needed. For manual/CLI runs only.
    """
    app = msal.PublicClientApplication(POC_CLIENT_ID, authority=f"https://login.microsoftonline.com/{tenant_id}")
    flow = app.initiate_device_flow(scopes=SCOPES)
    if "user_code" not in flow:
        raise RuntimeError(f"Device-code flow failed to start: {flow.get('error_description')}")
    print(flow["message"], flush=True)
    result = app.acquire_token_by_device_flow(flow)
    if "access_token" not in result:
        raise RuntimeError(f"Power BI sign-in failed: {result.get('error_description') or result.get('error')}")
    return result["access_token"]


class SignInRequired(Exception):
    """A device-code connection has no signed-in user in this server process yet."""


# shortcut: device-code sign-ins live in this process's memory (msal's own token
# cache refreshes them), so a server restart means signing in again; drop once a
# service principal is configured.
_device_apps: dict[str, msal.PublicClientApplication] = {}
_device_errors: dict[str, str] = {}


def start_device_sign_in(key: str, tenant_id: str | None) -> dict:
    """Starts a device-code sign-in for one connection and finishes it on a background thread."""
    app = msal.PublicClientApplication(
        POC_CLIENT_ID, authority=f"https://login.microsoftonline.com/{tenant_id or 'organizations'}"
    )
    flow = app.initiate_device_flow(scopes=SCOPES)
    if "user_code" not in flow:
        raise RuntimeError(f"Device-code flow failed to start: {flow.get('error_description')}")
    _device_errors.pop(key, None)

    def _finish() -> None:
        result = app.acquire_token_by_device_flow(flow)
        if "access_token" in result:
            _device_apps[key] = app
        else:
            _device_errors[key] = result.get("error_description") or result.get("error") or "Sign-in failed."

    threading.Thread(target=_finish, daemon=True).start()
    return {"user_code": flow["user_code"], "verification_uri": flow["verification_uri"],
            "expires_in": flow.get("expires_in")}


def device_sign_in_status(key: str) -> dict:
    return {"signed_in": _device_token(key) is not None, "error": _device_errors.get(key)}


def _device_token(key: str) -> str | None:
    app = _device_apps.get(key)
    accounts = app.get_accounts() if app else []
    result = app.acquire_token_silent(SCOPES, account=accounts[0]) if accounts else None
    return result.get("access_token") if result else None


def _session(config: dict) -> requests.Session:
    session = requests.Session()
    if config.get("device_key"):
        token = _device_token(config["device_key"])
        if token is None:
            raise SignInRequired("Sign in to Power BI first — this connection uses a device-code sign-in.")
        config = {"access_token": token}
    # shortcut: a pre-acquired (device-code) token skips the service principal; drop once one is configured.
    if config.get("access_token"):
        session.headers["Authorization"] = f"Bearer {config['access_token']}"
        return session
    app = msal.ConfidentialClientApplication(
        config["client_id"],
        authority=f"https://login.microsoftonline.com/{config['tenant_id']}",
        client_credential=config["client_secret"],
    )
    result = app.acquire_token_for_client(scopes=SCOPES)
    if "access_token" not in result:
        raise RuntimeError(f"Power BI sign-in failed: {result.get('error_description') or result.get('error')}")
    session.headers["Authorization"] = f"Bearer {result['access_token']}"
    return session


def _where(exc: Exception) -> str:
    """'Type: message (file:line)' so a parser bug in a customer's report can be located without reproducing it."""
    frame = traceback.extract_tb(exc.__traceback__)[-1]
    return f"{type(exc).__name__}: {exc} ({frame.filename.rsplit('/', 1)[-1].rsplit(chr(92), 1)[-1]}:{frame.lineno})"


def _request_error(path: str, resp) -> RuntimeError:
    hint = ""
    if resp.status_code == 401 and not resp.text.strip():
        hint = (" Power BI rejected the service principal — a Fabric admin must enable 'Service principals can"
                " use Fabric APIs' for a security group containing this app, and add it to the workspace.")
    return PowerBIRequestError(path, resp.status_code, f"{resp.text[:500]}{hint}")


class PowerBIRequestError(RuntimeError):
    def __init__(self, path: str, status_code: int, detail: str):
        self.path = path
        self.status_code = status_code
        super().__init__(f"GET {path} -> {status_code}: {detail}")


def _refresh_failure_status(exc: Exception) -> str:
    detail = str(exc).casefold()
    status_code = getattr(exc, "status_code", None)
    if status_code in (401, 403):
        return "Not Accessible"
    if any(phrase in detail for phrase in ("unsupported dataset", "dataset type is not supported",
                                           "operation is not supported", "not supported for this dataset")):
        return "Not applicable"
    if any(phrase in detail for phrase in ("no refresh schedule", "schedule is not configured",
                                           "refresh schedule is not configured")):
        return "No schedule configured"
    if status_code == 404:
        return "Not Accessible"
    return "Extraction failed"


def _refresh_schedule_status(schedule: dict) -> str:
    enabled = schedule.get("enabled")
    if enabled is False:
        return "Schedule disabled"
    if enabled is not True:
        return "Extraction failed"
    if not schedule.get("days") and not schedule.get("times"):
        return "No schedule configured"
    return "Successfully captured"


def _retry_delay(resp, attempt: int) -> float:
    retry_after = getattr(resp, "headers", {}).get("Retry-After")
    try:
        return max(0.0, min(float(retry_after), 300.0)) if retry_after is not None else float(2 ** attempt)
    except (TypeError, ValueError):
        return float(2 ** attempt)


def _get_response(session: requests.Session, url: str, timeout) -> requests.Response:
    for attempt in range(_MAX_REQUEST_ATTEMPTS):
        try:
            resp = session.get(url, timeout=timeout)
        except requests.RequestException:
            if attempt == _MAX_REQUEST_ATTEMPTS - 1:
                raise
            time.sleep(float(2 ** attempt))
            continue
        if resp.status_code not in _GET_RETRY_STATUSES or attempt == _MAX_REQUEST_ATTEMPTS - 1:
            return resp
        time.sleep(_retry_delay(resp, attempt))
    raise RuntimeError(f"GET {url} did not complete.")


def _post_response(session: requests.Session, url: str, *, json=None, timeout) -> requests.Response:
    for attempt in range(_MAX_REQUEST_ATTEMPTS):
        resp = session.post(url, json=json, timeout=timeout)
        if resp.status_code != 429 or attempt == _MAX_REQUEST_ATTEMPTS - 1:
            return resp
        time.sleep(_retry_delay(resp, attempt))
    raise RuntimeError(f"POST {url} did not complete.")


def _get_json(session: requests.Session, path: str) -> dict:
    resp = _get_response(session, f"{API}{path}", _REQUEST_TIMEOUT)
    if not resp.ok:
        raise _request_error(path, resp)
    body = resp.json()
    if not isinstance(body, dict):
        raise RuntimeError(f"GET {path} returned an unexpected response shape.")
    value = body.get("value")
    return value if isinstance(value, dict) else body


def _get(session: requests.Session, path: str) -> list[dict]:
    url = f"{API}{path}"
    rows = []
    while url:
        if urlparse(url).scheme != "https" or urlparse(url).netloc != urlparse(API).netloc:
            raise RuntimeError(f"Power BI returned an unsafe pagination URL for GET {path}.")
        resp = _get_response(session, url, _REQUEST_TIMEOUT)
        if not resp.ok:
            raise _request_error(path, resp)
        body = resp.json()
        if not isinstance(body, dict) or not isinstance(body.get("value"), list):
            raise RuntimeError(f"GET {path} returned an unexpected response shape.")
        rows.extend(body["value"])
        url = body.get("@odata.nextLink") or body.get("nextLink")
        if url and not isinstance(url, str):
            raise RuntimeError(f"GET {path} returned an invalid pagination URL.")
    return rows


def _safe_details(value):
    """Keep useful datasource connection metadata without persisting credential-like fields."""
    sensitive = ("credential", "password", "secret", "token", "authorization")
    if isinstance(value, dict):
        return {
            key: _safe_details(item) for key, item in value.items()
            if not any(term in key.casefold() for term in sensitive)
        }
    if isinstance(value, list):
        return [_safe_details(item) for item in value]
    return value


def discover_projects(config: dict) -> list[dict]:
    """Every workspace the service principal can see — a Power BI workspace is what a tracked Project is."""
    with _session(config) as session:
        return [{"id": g["id"], "name": g["name"]} for g in _get(session, "/groups")]


def _row_from_info(row: dict, columns: dict[str, str]) -> dict:
    # executeQueries returns INFO.VIEW columns keyed "[Name]".
    clean = {k.strip("[]"): v for k, v in row.items()}
    return {header: clean.get(src) for src, header in columns.items()}


def _status(out: dict, object_type: str, object_id: str, name: str | None, step: str, status: str,
            source: str | None, detail: str | None = None) -> None:
    out["extraction_status"].append({
        "Object Type": object_type, "Object ID": object_id, "Object Name": name, "Step": step,
        "Status": status, "Source": source, "Detail": detail,
    })


def _execute_info(session: requests.Session, group_id: str, ds_id: str, query: str) -> list[dict]:
    body = {"queries": [{"query": f"EVALUATE {query}"}], "serializerSettings": {"includeNulls": True}}
    resp = _post_response(
        session, f"{API}/groups/{group_id}/datasets/{ds_id}/executeQueries", json=body, timeout=_REQUEST_TIMEOUT,
    )
    if resp.status_code == 404:
        # A report can sit on a dataset that lives in another workspace: the group-less endpoint finds it wherever it is.
        resp = _post_response(session, f"{API}/datasets/{ds_id}/executeQueries", json=body, timeout=_REQUEST_TIMEOUT)
    if not resp.ok:
        raise RuntimeError(f"executeQueries {query} -> {resp.status_code}: {resp.text[:300]}")
    return resp.json()["results"][0]["tables"][0].get("rows", [])


def _extract_model(session: requests.Session, group_id: str, dataset: dict, out: dict) -> None:
    ds_id, ds_name = dataset["id"], dataset.get("name")
    model: dict[str, list] = {key: [] for key, _ in _MODEL_QUERIES.values()}
    try:
        for query, (key, columns) in _MODEL_QUERIES.items():
            parsed = ({"Dataset ID": ds_id, **_row_from_info(r, columns), "Lineage Source": "INFO.VIEW"}
                      for r in _execute_info(session, group_id, ds_id, query))
            # The engine's hidden per-table "RowNumber-<guid>" column isn't a real model column.
            model[key].extend(r for r in parsed if not str(r.get("Column Name") or "").startswith("RowNumber-"))
        # Only kept once all three succeed, so a fallback below never duplicates rows.
        for key, rows in model.items():
            out[key].extend(rows)
        _status(out, "Dataset", ds_id, ds_name, "Semantic model", "Succeeded", "INFO.VIEW")
        try:
            out["dataset_relationships"].extend(
                {"Dataset ID": ds_id, **_row_from_info(r, _RELATIONSHIP_COLUMNS), "Lineage Source": "INFO.VIEW"}
                for r in _execute_info(session, group_id, ds_id, "INFO.VIEW.RELATIONSHIPS()")
            )
            _status(out, "Dataset", ds_id, ds_name, "Relationships", "Succeeded", "INFO.VIEW")
        except Exception as exc:
            out["errors"].append({"Object Type": "Relationships", "Object ID": ds_id, "Error": str(exc)})
            _status(out, "Dataset", ds_id, ds_name, "Relationships", "Failed", "INFO.VIEW", str(exc))
        return
    except Exception as exc:
        info_error = exc
    if not dataset.get("addRowsAPIEnabled"):
        out["errors"].append({"Object Type": "Dataset", "Object ID": ds_id, "Error": str(info_error)})
        _status(out, "Dataset", ds_id, ds_name, "Semantic model", "Failed", "INFO.VIEW", str(info_error))
        return
    # Push dataset: INFO functions may be unavailable, but its schema is exposed directly.
    try:
        for table in _get(session, f"/groups/{group_id}/datasets/{ds_id}/tables"):
            out["dataset_tables"].append({"Dataset ID": ds_id, "Table Name": table["name"], "Is Hidden": None,
                                          "Storage Mode": "Push", "Expression": None, "Lineage Source": "Push API"})
            out["table_sources"].append({"Dataset ID": ds_id, "Table Name": table["name"], "Source Type": "Push",
                                         "Server": None, "Database": None, "Schema": None, "Object": None,
                                         "Native SQL": None, "M Expression": None, "Lineage Source": "Push API"})
            out["dataset_columns"].extend(
                {"Dataset ID": ds_id, "Table Name": table["name"], "Column Name": c["name"],
                 "Data Type": c.get("dataType"), "Is Hidden": None, "Expression": None, "Source Column": None,
                 "Format String": None, "Lineage Source": "Push API"}
                for c in table.get("columns", [])
            )
            out["dataset_measures"].extend(
                {"Dataset ID": ds_id, "Table Name": table["name"], "Measure Name": m["name"],
                 "Expression": m.get("expression"), "Format String": m.get("formatString"),
                 "Is Hidden": m.get("isHidden"), "Lineage Source": "Push API"}
                for m in table.get("measures", [])
            )
        _status(out, "Dataset", ds_id, ds_name, "Semantic model", "Succeeded", "Push API",
                f"INFO.VIEW unavailable for a push dataset: {info_error}")
    except Exception as exc:
        out["errors"].append({"Object Type": "Dataset", "Object ID": ds_id, "Error": str(exc)})
        _status(out, "Dataset", ds_id, ds_name, "Semantic model", "Failed", "Push API", str(exc))


def parse_m_source(expression: str | None) -> dict:
    """Best-effort read of a Power Query (M) table source: connector function, server, database, schema, object."""
    out = {"Source Type": None, "Server": None, "Database": None, "Schema": None, "Object": None, "Native SQL": None}
    if not expression:
        return out
    fn = _M_FUNCTION.search(expression)
    if fn:
        out["Source Type"] = fn.group(1)
        args = [a.replace('""', '"') for a in _M_STRING.findall(fn.group(2))]
        out["Server"] = args[0] if args else None
        out["Database"] = args[1] if len(args) > 1 else None
    nav = {}
    for key, value in _M_NAV.findall(expression):
        nav.setdefault(key, value)  # first navigation step names the database-level object
    # HierarchicalNavigation steps say what each Name is: {[Name="public",Kind="Schema"]}.
    kinds = {kind: name for name, kind in reversed(_M_KIND.findall(expression))}
    out["Database"] = out["Database"] or kinds.get("Database") or nav.get("Database")
    out["Schema"] = nav.get("Schema") or kinds.get("Schema")
    out["Object"] = nav.get("Item") or kinds.get("Table") or kinds.get("View") or nav.get("Name")
    if (sql := _M_NATIVE_SQL.search(expression)):
        text = (sql.group(1) or sql.group(2)).replace('""', '"')
        for escape, char in _M_ESCAPES.items():
            text = text.replace(escape, char)
        out["Native SQL"] = text.strip()
    if "Value.NativeQuery" in expression:
        out["Object"] = out["Object"] or "(native SQL query)"
    return out


def dax_references(expression: str | None, own_table: str, measures: set[tuple[str, str]],
                   measure_names: dict[str, str]) -> set[tuple[str, str, str]]:
    """
    (table, name, kind) for every column/measure a DAX expression references.
    `measures` is {(table, measure)}; `measure_names` maps a measure name to
    its home table, since DAX references measures without a table.
    """
    refs = set()
    for quoted, bare, name in _DAX_REF.findall(_DAX_STRING.sub('""', expression or "")):
        table = (quoted.replace("''", "'") if quoted else bare) or None
        if table is None:
            if name in measure_names:
                refs.add((measure_names[name], name, "Measure"))
            else:  # unqualified column reference inside a calculated column
                refs.add((own_table, name, "Column"))
        else:
            refs.add((table, name, "Measure" if (table, name) in measures else "Column"))
    return refs


def _scan_workspace(session: requests.Session, workspace_id: str) -> dict[str, dict]:
    """
    The admin scanner's view of one workspace's datasets (M sources, DAX for
    every measure/column), keyed by dataset id. Needs a Fabric admin user or
    a service principal allowed to use read-only admin APIs — raises otherwise.
    """
    resp = _post_response(
        session,
        f"{API}/admin/workspaces/getInfo?lineage=True&datasourceDetails=True&datasetSchema=True&datasetExpressions=True",
        json={"workspaces": [workspace_id]}, timeout=_REQUEST_TIMEOUT,
    )
    if not resp.ok:
        raise RuntimeError(f"Scanner getInfo -> {resp.status_code}: {resp.text[:300] or 'not a Fabric admin'}")
    scan_id = resp.json()["id"]
    for _ in range(60):
        status = _get_response(
            session, f"{API}/admin/workspaces/scanStatus/{scan_id}", _REQUEST_TIMEOUT,
        ).json()
        if status.get("status") == "Succeeded":
            break
        time.sleep(2)
    else:
        raise RuntimeError("Scanner did not finish within 2 minutes.")
    result = _get_response(
        session, f"{API}/admin/workspaces/scanResult/{scan_id}", _REQUEST_TIMEOUT,
    ).json()
    return {d["id"]: d for w in result.get("workspaces", []) for d in w.get("datasets", [])}


def _get_model_definition(session: requests.Session, workspace_id: str, item_id: str,
                          kind: str = "semanticModels") -> dict[str, str]:
    """
    An item's definition files ({path: text}) via Fabric's getDefinition — for a
    semantic model (kind="semanticModels") the one non-admin route to DAX/M as TMDL,
    for a report (kind="reports") the route that still works when Export is refused.
    Needs write permission on the item (owner, or Contributor+ on the workspace);
    raises otherwise.
    """
    url = f"{FABRIC_API}/workspaces/{workspace_id}/{kind}/{item_id}/getDefinition"
    resp = _post_response(session, url, timeout=_REQUEST_TIMEOUT)
    if resp.status_code == 202:  # long-running operation: poll, then fetch its result
        location = resp.headers["Location"]
        for _ in range(60):
            time.sleep(int(resp.headers.get("Retry-After") or 2))
            resp = _get_response(session, location, _REQUEST_TIMEOUT)
            status = resp.json().get("status") if resp.ok else None
            if status in ("Succeeded", "Failed"):
                break
        else:
            raise RuntimeError("getDefinition did not finish within 2 minutes.")
        if status != "Succeeded":
            raise RuntimeError(f"getDefinition failed: {resp.text[:300]}")
        resp = _get_response(session, f"{location}/result", _REQUEST_TIMEOUT)
    if not resp.ok:
        raise RuntimeError(f"getDefinition -> {resp.status_code}: {resp.text[:300]}")
    return {p["path"]: base64.b64decode(p["payload"]).decode("utf-8", "replace")
            for p in resp.json()["definition"]["parts"]}


def _tmdl_name(raw: str) -> str:
    raw = raw.strip()
    return raw[1:-1].replace("''", "'") if raw.startswith("'") and raw.endswith("'") else raw


def _tmdl_expression(lines: list[str], i: int, depth: int, rest: str) -> tuple[str, int]:
    """
    The expression after `=` on line i (declared at `depth` tabs): inline, a
    ``` fenced block, or the lines indented past the declaration's properties.
    Returns (expression, index of the next unread line).
    """
    i += 1
    if rest.startswith("```"):
        body = []
        while i < len(lines) and lines[i].strip() != "```":
            body.append(lines[i])
            i += 1
        return textwrap.dedent("\n".join(body)).strip(), i + 1
    if rest:
        return rest, i
    body = []
    while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip("\t")) > depth + 1):
        body.append(lines[i])
        i += 1
    return textwrap.dedent("\n".join(body).expandtabs(4)).strip(), i


# `expression Server = "x" meta [IsParameterQuery=true, Type="Text"]` in definition/expressions.tmdl.
_TMDL_EXPR = re.compile(r"^expression\s+('(?:[^']|'')*'|[^=\s]+)\s*=\s*(.*)$")


def _parse_tmdl_expressions(text: str, definition_file: str) -> list[dict]:
    """Shared M queries and parameters of a model: [{name, expression, is_parameter, type}]."""
    lines, i, found = text.splitlines(), 0, []
    while i < len(lines):
        decl = _TMDL_EXPR.match(lines[i])
        if decl is None:
            i += 1
            continue
        expr, i = _tmdl_expression(lines, i, 0, decl.group(2).strip())
        meta = re.search(r"\bmeta\s*\[(.*)\]\s*$", expr, re.S)
        type_ = re.search(r'\bType\s*=\s*"([^"]*)"', meta.group(1)) if meta else None
        found.append({"name": _tmdl_name(decl.group(1)), "expression": expr, "definition_file": definition_file,
                      "is_parameter": bool(meta and "IsParameterQuery=true" in meta.group(1).replace(" ", "")),
                      "type": type_.group(1) if type_ else None})
    return found


def _parse_tmdl_roles(files: dict[str, str]) -> list[dict]:
    roles = []
    seen_roles = set()
    for path, text in files.items():
        if not (path.startswith("definition/roles") and path.endswith(".tmdl")):
            continue
        lines, i, role = text.splitlines(), 0, None
        while i < len(lines):
            line = lines[i]
            depth = len(line) - len(line.lstrip("\t"))
            prop = line.strip()
            if depth == 0 and prop.startswith("role "):
                name = _tmdl_name(prop[5:].strip())
                if name in seen_roles:
                    role = None
                    i += 1
                    continue
                seen_roles.add(name)
                role = {
                    "name": name, "model_permission": None, "table_permissions": [],
                    "definition_file": path,
                }
                roles.append(role)
                i += 1
                continue
            if role is None:
                i += 1
                continue
            if depth == 1 and prop.startswith("modelPermission:"):
                role["model_permission"] = prop.split(":", 1)[1].strip()
                i += 1
                continue
            match = re.match(r"^tablePermission\s+('(?:[^']|'')*'|[^\s=]+)\s*=\s*(.*)$", prop)
            if depth == 1 and match:
                expression, i = _tmdl_expression(lines, i, depth, match.group(2).strip())
                role["table_permissions"].append({
                    "table": _tmdl_name(match.group(1)), "expression": expression or None,
                    "definition_file": path,
                })
                continue
            i += 1
    return roles


def parse_tmdl(files: dict[str, str]) -> dict:
    """
    TMDL table files → the admin scanner's dataset shape ({"tables": [{name,
    expression, measures, columns, source, hierarchies}], "expressions": [...]})
    so _apply_model_definition serves both. Calculated tables carry their DAX
    as "expression"; M partitions land in "source"; a column's physical name
    is "source_column".
    """
    tables = []
    expressions = _parse_tmdl_expressions(
        files.get("definition/expressions.tmdl", ""), "definition/expressions.tmdl",
    )
    for path, text in files.items():
        if not (path.startswith("definition/tables/") and path.endswith(".tmdl")):
            continue
        lines, i = text.splitlines(), 0
        table: dict | None = None
        current: dict | None = None  # the measure/column whose property lines are being read
        partition_kind = None
        while i < len(lines):
            line = lines[i]
            depth = len(line) - len(line.lstrip("\t"))
            prop = line.strip()
            if current is not None and depth == 2 and prop.startswith("sourceColumn:"):
                current["source_column"] = _tmdl_name(prop.split(":", 1)[1])
            elif current is not None and depth == 2 and prop.startswith("formatString:"):
                current["format_string"] = prop.split(":", 1)[1].strip()
            elif table and depth == 3 and prop.startswith("column:") and table["hierarchies"] \
                    and table["hierarchies"][-1]["levels"]:
                table["hierarchies"][-1]["levels"][-1]["column"] = _tmdl_name(prop.split(":", 1)[1])
            decl = _TMDL_DECL.match(prop)
            if decl is None:
                i += 1
                continue
            kind, name, rest = decl.group(1), _tmdl_name(decl.group(2)), (decl.group(3) or "").strip()
            if kind == "table" and depth == 0:
                current = None
                table = {
                    "name": name, "measures": [], "columns": [], "source": [], "hierarchies": [],
                    "definition_file": path,
                }
                tables.append(table)
                i += 1
            elif table is None:
                i += 1
            elif kind in ("measure", "column") and depth == 1:
                expr, i = _tmdl_expression(lines, i, depth, rest) if decl.group(3) is not None else (None, i + 1)
                current = {"name": name, "expression": expr}
                table[f"{kind}s"].append(current)
            elif kind == "hierarchy" and depth == 1:
                current = None
                table["hierarchies"].append({"name": name, "levels": []})
                i += 1
            elif kind == "level" and depth == 2 and table["hierarchies"]:
                table["hierarchies"][-1]["levels"].append({"name": name, "column": None})
                i += 1
            elif kind == "partition" and depth == 1:
                current = None
                partition_kind = rest  # "m", "calculated", "entity"…
                i += 1
            elif kind == "source" and depth == 2:
                expr, i = _tmdl_expression(lines, i, depth, rest)
                if partition_kind == "calculated":
                    table["expression"] = expr
                elif partition_kind == "m":
                    table["source"].append({"expression": expr})
            else:
                i += 1
    role_definition_files = [
        path for path in files
        if path.startswith("definition/roles") and path.endswith(".tmdl")
    ]
    return {
        "tables": tables, "expressions": expressions, "roles": _parse_tmdl_roles(files),
        "role_definition_files": role_definition_files,
    }


def _apply_model_definition(models: dict[str, dict], out: dict, lineage_source: str) -> None:
    """Fills what INFO.VIEW can't give: M sources per table and missing DAX expressions."""
    measures = {(m["Dataset ID"], m["Table Name"], m["Measure Name"]): m for m in out["dataset_measures"]}
    columns = {(c["Dataset ID"], c["Table Name"], c["Column Name"]): c for c in out["dataset_columns"]}
    tables = {(t["Dataset ID"], t["Table Name"]): t for t in out["dataset_tables"]}
    sourced = {(s["Dataset ID"], s["Table Name"]) for s in out["table_sources"]}
    for ds_id, ds in models.items():
        out["dataset_expressions"].extend(
            {"Dataset ID": ds_id, "Name": e["name"], "Expression": e["expression"], "Is Parameter": e["is_parameter"],
             "Parameter Type": e["type"], "Lineage Source": lineage_source,
             "Definition File": e["definition_file"]}
            for e in ds.get("expressions", [])
        )
        for table in ds.get("tables", []):
            tname = table.get("name")
            row = tables.get((ds_id, tname))
            if row is not None and not row.get("Expression") and table.get("expression"):
                row["Expression"], row["Lineage Source"] = table["expression"], lineage_source
                row["Definition File"] = table["definition_file"]
            for m in table.get("measures", []):
                row = measures.get((ds_id, tname, m.get("name")))
                if row is not None and not row.get("Expression") and m.get("expression"):
                    row["Expression"], row["Lineage Source"] = m["expression"], lineage_source
                    row["Definition File"] = table["definition_file"]
                if row is not None and not row.get("Format String") and m.get("format_string"):
                    row["Format String"] = m["format_string"]
                    row["Definition File"] = table["definition_file"]
            for c in table.get("columns", []):
                row = columns.get((ds_id, tname, c.get("name")))
                if row is not None and not row.get("Expression") and c.get("expression"):
                    row["Expression"], row["Lineage Source"] = c["expression"], lineage_source
                    row["Definition File"] = table["definition_file"]
                if row is not None and not row.get("Source Column") and c.get("source_column"):
                    row["Source Column"] = c["source_column"]
                    row["Definition File"] = table["definition_file"]
                if row is not None and not row.get("Format String") and c.get("format_string"):
                    row["Format String"] = c["format_string"]
                    row["Definition File"] = table["definition_file"]
            for h in table.get("hierarchies", []):
                out["dataset_hierarchies"].extend(
                    {"Dataset ID": ds_id, "Table Name": tname, "Hierarchy Name": h["name"], "Level Name": lv["name"],
                     "Column Name": lv.get("column"), "Ordinal": n, "Definition File": table["definition_file"],
                     "Lineage Source": lineage_source}
                    for n, lv in enumerate(h["levels"])
                )
            m_expr = "\n".join(s.get("expression", "") for s in table.get("source", []) if s.get("expression"))
            if m_expr and (ds_id, tname) not in sourced:
                sourced.add((ds_id, tname))
                out["table_sources"].append({"Dataset ID": ds_id, "Table Name": tname, **parse_m_source(m_expr),
                                             "M Expression": m_expr, "Lineage Source": lineage_source,
                                             "Definition File": table["definition_file"]})


def _apply_dataset_level_sources(out: dict) -> None:
    """
    Without the scanner, a single-source dataset's tables still share its one
    server/database (from /datasources) — recorded as such, object unknown.
    """
    by_dataset: dict[str, list] = {}
    for s in out["dataset_datasources"]:
        by_dataset.setdefault(s["Dataset ID"], []).append(s)
    sourced = {(s["Dataset ID"], s["Table Name"]) for s in out["table_sources"]}
    for t in out["dataset_tables"]:
        key = (t["Dataset ID"], t["Table Name"])
        sources = by_dataset.get(t["Dataset ID"], [])
        if key in sourced or t.get("Expression") or len(sources) != 1:  # calculated tables have no source
            continue
        details = sources[0].get("Connection Details") or {}
        out["table_sources"].append({
            "Dataset ID": t["Dataset ID"], "Table Name": t["Table Name"], "Source Type": sources[0].get("Datasource Type"),
            "Server": details.get("server") or details.get("url") or details.get("path"),
            "Database": details.get("database"), "Schema": None, "Object": None, "Native SQL": None,
            "M Expression": None, "Lineage Source": "Datasources API (dataset-level)",
        })


def _build_expression_references(out: dict) -> None:
    measures = {(m["Dataset ID"], m["Table Name"], m["Measure Name"]) for m in out["dataset_measures"]}
    for ds_id in {t["Dataset ID"] for t in out["dataset_tables"]}:
        ds_measures = {(t, n) for d, t, n in measures if d == ds_id}
        names = {n: t for t, n in ds_measures}
        objects = (
            [(m["Table Name"], m["Measure Name"], "Measure", m.get("Expression")) for m in out["dataset_measures"]
             if m["Dataset ID"] == ds_id]
            + [(c["Table Name"], c["Column Name"], "Column", c.get("Expression")) for c in out["dataset_columns"]
               if c["Dataset ID"] == ds_id and c.get("Expression")]
            + [(t["Table Name"], t["Table Name"], "Table", t.get("Expression")) for t in out["dataset_tables"]
               if t["Dataset ID"] == ds_id and t.get("Expression")]
        )
        for table, name, kind, expr in objects:
            for ref_table, ref_name, ref_kind in sorted(dax_references(expr, table, ds_measures, names)):
                out["expression_references"].append({
                    "Dataset ID": ds_id, "Table Name": table, "Object Name": name, "Object Kind": kind,
                    "Referenced Table": ref_table, "Referenced Name": ref_name, "Referenced Kind": ref_kind,
                })


def _build_lineage(out: dict) -> None:
    """One row per field usage, resolved through the model to its source — mirrors the powerbi_field_lineage view."""
    reports = {r["Report ID"]: r for r in out["reports"]}
    datasets = {d["Dataset ID"]: d.get("Dataset Name") for d in out["datasets"]}
    pages = {(p["Report ID"], p["Page Name"]): p.get("Display Name") for p in out["report_pages"]}
    visuals = {
        (v["Report ID"], v["Page Name"], v.get("Visual ID") or v.get("Visual Name")): v for v in out["visuals"]
    }
    columns = {(c["Dataset ID"], c["Table Name"], c["Column Name"]): c for c in out["dataset_columns"]}
    measures = {(m["Dataset ID"], m["Table Name"], m["Measure Name"]): m for m in out["dataset_measures"]}
    report_measures = {(m["Report ID"], m["Table Name"], m["Measure Name"]): m for m in out["report_measures"]}
    sources = {(s["Dataset ID"], s["Table Name"]): s for s in out["table_sources"]}
    for u in out["field_usage"]:
        report = reports.get(u["Report ID"], {})
        ds_id = report.get("Dataset ID")
        key = (ds_id, u["Table Name"], u["Field Name"])
        model_obj = measures.get(key) if u["Field Kind"] == "Measure" else columns.get(key)
        report_measure = report_measures.get((u["Report ID"], u["Table Name"], u["Field Name"]))
        if ds_id not in datasets:
            resolution = "Dataset not in workspace"
        elif model_obj:
            resolution = "Resolved"
        elif report_measure:
            resolution = "Report measure"
        else:
            resolution = "Unresolved"
        visual_id = u.get("Visual ID") or u.get("Visual Name")
        visual = visuals.get((u["Report ID"], u["Page Name"], visual_id), {})
        source = sources.get((ds_id, u["Table Name"]), {})
        out["lineage"].append({
            "Report ID": u["Report ID"], "Report Name": report.get("Report Name"),
            "Page Name": u["Page Name"], "Page": pages.get((u["Report ID"], u["Page Name"])),
            "Visual ID": visual_id, "Visual Name": visual.get("Visual Name"),
            "Visual": visual.get("Title") or visual.get("Visual Type"),
            "Visual Type": visual.get("Visual Type"), "Usage Level": u["Usage Level"], "Usage Role": u["Usage Role"],
            "Field Kind": u["Field Kind"], "Table Name": u["Table Name"], "Field Name": u["Field Name"],
            "Aggregation": u["Aggregation"], "Dataset ID": ds_id, "Dataset Name": datasets.get(ds_id),
            "Data Type": (model_obj or {}).get("Data Type") or (report_measure or {}).get("Data Type"),
            "Expression": (model_obj or {}).get("Expression") or (report_measure or {}).get("Expression"),
            "Source Column": (model_obj or {}).get("Source Column"),
            "Format String": (model_obj or {}).get("Format String") or (report_measure or {}).get("Format String"),
            "Source Type": source.get("Source Type"), "Source Database": source.get("Database"),
            "Source Object": ".".join(p for p in (source.get("Schema"), source.get("Object")) if p) or None,
            "Native SQL": source.get("Native SQL"),
            "Resolution": resolution, "Definition File": u.get("Definition File"),
        })


def extract_workspace_metadata(
    connection_config: dict,
    workspace_id: str,
    on_progress: Callable[[int, int], None] | None = None,
    workspace_name: str | None = None,
) -> dict:
    """
    connection_config: {tenant_id, client_id, client_secret} — a Connection
    row's Power BI fields, decrypted. `workspace_id` is the tracked
    Project's external_id (the Power BI group id); `workspace_name` its
    display name, stamped on the report and dataset rows.

    Returns one list of row-dicts per key below (same "sheet of rows" shape
    as tableau_extractor.extract_site_metadata), stored as reports.metadata
    and normalized into powerbi_* by powerbi_metadata_normalizer. A failure
    on one report/dataset is recorded under "errors" rather than failing
    the whole run; failing to list the workspace's contents does fail it.
    """
    out: dict[str, list] = {k: [] for k in SHEETS}
    base = f"/groups/{workspace_id}"
    with _session(connection_config) as session:
        reports = _get(session, f"{base}/reports")
        dashboards = _get(session, f"{base}/dashboards")
        datasets = _get(session, f"{base}/datasets")

        total = len(reports) + len(dashboards) + len(datasets)
        done = 0

        def _bump() -> None:
            nonlocal done
            done += 1
            if on_progress:
                on_progress(done, total)

        dataset_names = {d["id"]: d.get("name") for d in datasets}
        for r in reports:
            dataset_id = r.get("datasetId")
            model_name = dataset_names.get(dataset_id)
            report_row = {
                "Report ID": r["id"], "Report Name": r.get("name"),
                "Workspace": workspace_name or "Not returned by workspace discovery",
                "Workspace ID": workspace_id,
                "Report Type": r.get("reportType"),
                "Dataset ID": dataset_id,
                "Semantic Model": model_name or (
                    "Not associated with a semantic model" if dataset_id is None
                    else "Dataset name not returned by Power BI API"
                ),
                "Web URL": r.get("webUrl"),
                "Created By": r.get("createdBy") or "Not returned by Power BI API",
                "Modified By": r.get("modifiedBy") or "Not returned by Power BI API",
                "Created Date": r.get("createdDateTime") or "Not returned by Power BI API",
                "Modified Date": r.get("modifiedDateTime") or "Not returned by Power BI API",
                "Subscription": "Not Accessible",
                "Subscription Metadata Source": (
                    f"GET {base}/reports/{r['id']}/subscriptions "
                    "(subscriptions visible to the scanning identity)"
                ),
                "No. of Pages": "Not Accessible", "Page Count Status": "Not available",
                "Page Count Metadata Source": f"GET {base}/reports/{r['id']}/pages",
                "Report Metadata Source": f"GET {base}/reports",
                "Definition Format": None, "Definition Source": None, "Theme": None,
            }
            out["reports"].append(report_row)
            try:
                subscriptions = _get(session, f"{base}/reports/{r['id']}/subscriptions")
                report_row["Subscription"] = "Yes" if subscriptions else "No"
                _status(out, "Report", r["id"], r.get("name"), "Subscriptions", "Succeeded",
                        f"GET {base}/reports/{r['id']}/subscriptions")
            except Exception as exc:
                out["errors"].append({"Object Type": "ReportSubscription", "Object ID": r["id"], "Error": str(exc)})
                _status(out, "Report", r["id"], r.get("name"), "Subscriptions", "Unavailable",
                        f"GET {base}/reports/{r['id']}/subscriptions", str(exc))
            # Paginated reports have no pages endpoint and no visual definition.
            if r.get("reportType") != "PaginatedReport":
                try:
                    out["report_pages"].extend(
                        {"Report ID": r["id"], "Page ID": p["name"], "Page Name": p["name"],
                         "Display Name": p.get("displayName"),
                         "Order": p.get("order"), "Is Hidden": None, "Width": None, "Height": None,
                         "Display Option": None, "Metadata Source": f"GET {base}/reports/{r['id']}/pages"}
                        for p in _get(session, f"{base}/reports/{r['id']}/pages")
                    )
                    _status(out, "Report", r["id"], r.get("name"), "Pages", "Succeeded",
                            f"GET {base}/reports/{r['id']}/pages")
                except Exception as exc:
                    out["errors"].append({"Object Type": "Report", "Object ID": r["id"], "Error": str(exc)})
                    _status(out, "Report", r["id"], r.get("name"), "Pages", "Failed", "REST API", str(exc))
                try:
                    # shortcut: Export downloads the whole .pbix (import-mode data included) just for its
                    # report definition; Fabric's getDefinition is the fallback for models Export refuses
                    # (e.g. PremiumFiles) and needs write permission on the report.
                    source = f"GET {base}/reports/{r['id']}/Export"
                    try:
                        resp = _get_response(
                            session, f"{API}{base}/reports/{r['id']}/Export", (10, 600),
                        )
                        if not resp.ok:
                            raise RuntimeError(f"Export -> {resp.status_code}: {resp.text[:300]}")
                        parsed = parse_pbix(r["id"], resp.content)
                    except Exception as export_exc:
                        try:
                            parsed = parse_definition_parts(
                                r["id"], _get_model_definition(session, workspace_id, r["id"], "reports"))
                            source = f"POST {FABRIC_API}/workspaces/{workspace_id}/reports/{r['id']}/getDefinition"
                        except Exception as fabric_exc:
                            raise RuntimeError(f"{_where(export_exc)} | Fabric getDefinition fallback: {_where(fabric_exc)}") from None
                    for key in ("visuals", "visual_sorts", "visual_formatting", "visual_conditional_formats",
                                "field_usage", "report_measures"):
                        for row in parsed[key]:
                            row["Metadata Source"] = f"{source} ({parsed['format']})"
                        out[key].extend(parsed[key])
                    pages = {(pg["Report ID"], pg["Page Name"]): pg for pg in out["report_pages"]}
                    for pg in parsed["pages"]:
                        key = (pg["Report ID"], pg["Page Name"])
                        row = pages.get(key)
                        if row is None:
                            row = {
                                "Report ID": r["id"], "Page Name": pg["Page Name"],
                                "Page ID": pg.get("Page ID") or pg["Page Name"],
                                "Display Name": pg.get("Display Name"), "Order": None,
                                "Is Hidden": pg.get("Is Hidden"), "Width": pg.get("Width"),
                                "Height": pg.get("Height"), "Display Option": pg.get("Display Option"),
                                "Definition File": pg.get("Definition File"),
                                "Metadata Source": f"{source} ({parsed['format']})",
                            }
                            out["report_pages"].append(row)
                            pages[key] = row
                        else:
                            row.update({
                                k: pg[k] for k in (
                                    "Page ID", "Is Hidden", "Width", "Height", "Display Option", "Definition File"
                                )
                            })
                            row["Metadata Source"] = f"{row['Metadata Source']} + {source} ({parsed['format']})"
                    out["reports"][-1]["Definition Format"], out["reports"][-1]["Theme"] = parsed["format"], parsed["theme"]
                    out["reports"][-1]["Definition Source"] = source
                    _status(out, "Report", r["id"], r.get("name"), "Visuals & fields", "Succeeded",
                            f"{source} ({parsed['format']})")
                except Exception as exc:
                    out["errors"].append({"Object Type": "ReportDefinition", "Object ID": r["id"], "Error": str(exc)})
                    _status(out, "Report", r["id"], r.get("name"), "Visuals & fields", "Failed", "Report export",
                            str(exc))
            _bump()

        for d in dashboards:
            out["dashboards"].append({
                "Dashboard ID": d["id"], "Dashboard Name": d.get("displayName"),
                "Is Read Only": d.get("isReadOnly"), "Web URL": d.get("webUrl"),
                "Workspace": workspace_name, "Workspace ID": workspace_id,
                "Metadata Source": f"GET {base}/dashboards",
            })
            try:
                out["dashboard_tiles"].extend(
                    {"Dashboard ID": d["id"], "Tile ID": t["id"], "Title": t.get("title"),
                     "Report ID": t.get("reportId"), "Dataset ID": t.get("datasetId"),
                     "Workspace": workspace_name, "Workspace ID": workspace_id,
                     "Metadata Source": f"GET {base}/dashboards/{d['id']}/tiles"}
                    for t in _get(session, f"{base}/dashboards/{d['id']}/tiles")
                )
            except Exception as exc:
                out["errors"].append({"Object Type": "Dashboard", "Object ID": d["id"], "Error": str(exc)})
            _bump()

        refresh_schedules: dict[str, dict] = {}
        refresh_statuses: dict[str, str] = {}
        datasource_statuses: dict[str, str] = {}
        role_definitions: dict[str, list[dict]] = {}
        role_definition_files: dict[str, list[str]] = {}
        role_statuses: dict[str, str] = {}
        for ds in datasets:
            ds_id = ds["id"]
            out["datasets"].append({
                "Dataset ID": ds_id, "Dataset Name": ds.get("name"), "Configured By": ds.get("configuredBy"),
                "Workspace": workspace_name, "Workspace ID": workspace_id,
                "Is Refreshable": ds.get("isRefreshable"), "Target Storage Mode": ds.get("targetStorageMode"),
                "Created Date": ds.get("createdDate"), "Web URL": ds.get("webUrl"),
                "Metadata Source": f"GET {base}/datasets",
            })
            try:
                datasource_rows = [
                    {"Dataset ID": ds_id, "Datasource Type": s.get("datasourceType"),
                     "Datasource ID": s.get("datasourceId"), "Gateway ID": s.get("gatewayId"),
                     "Connection Details": _safe_details(s.get("connectionDetails")),
                     "Metadata Source": f"GET {base}/datasets/{ds_id}/datasources"}
                    for s in _get(session, f"{base}/datasets/{ds_id}/datasources")
                ]
                out["dataset_datasources"].extend(datasource_rows)
                datasource_statuses[ds_id] = "Available" if datasource_rows else "No data sources returned by API"
            except Exception as exc:
                datasource_statuses[ds_id] = "Not Accessible"
                out["errors"].append({"Object Type": "Datasource", "Object ID": ds_id, "Error": str(exc)})
                _status(out, "Dataset", ds_id, ds.get("name"), "Datasources", "Unavailable",
                        f"GET {base}/datasets/{ds_id}/datasources", str(exc))

            if ds.get("isRefreshable") is False:
                refresh_statuses[ds_id] = "Not applicable"
                _status(out, "Dataset", ds_id, ds.get("name"), "Refresh schedule", "Not applicable",
                            f"GET {base}/datasets", "Power BI reports this dataset as not refreshable.")
            else:
                try:
                    schedule = _get_json(session, f"{base}/datasets/{ds_id}/refreshSchedule")
                    refresh_schedules[ds_id] = schedule
                    refresh_statuses[ds_id] = _refresh_schedule_status(schedule)
                    _status(
                            out, "Dataset", ds_id, ds.get("name"), "Refresh schedule",
                            "Succeeded" if refresh_statuses[ds_id] != "Extraction failed" else "Failed",
                            f"GET {base}/datasets/{ds_id}/refreshSchedule",
                            None if refresh_statuses[ds_id] == "Successfully captured"
                            else refresh_statuses[ds_id],
                    )
                except Exception as exc:
                    refresh_statuses[ds_id] = _refresh_failure_status(exc)
                    if refresh_statuses[ds_id] not in ("No schedule configured", "Not applicable"):
                            out["errors"].append({"Object Type": "Refresh Schedule", "Object ID": ds_id, "Error": str(exc)})
                    _status(
                            out, "Dataset", ds_id, ds.get("name"), "Refresh schedule",
                            "Succeeded" if refresh_statuses[ds_id] == "No schedule configured"
                            else "Not applicable" if refresh_statuses[ds_id] == "Not applicable"
                            else "Unavailable" if refresh_statuses[ds_id] == "Not Accessible"
                            else "Failed",
                            f"GET {base}/datasets/{ds_id}/refreshSchedule", refresh_statuses[ds_id])

            _extract_model(session, workspace_id, ds, out)
            try:
                model_definition = parse_tmdl(_get_model_definition(session, workspace_id, ds_id))
                role_definitions[ds_id] = model_definition["roles"]
                role_definition_files[ds_id] = model_definition["role_definition_files"]
                role_statuses[ds_id] = (
                    "Roles found" if model_definition["roles"] else "No RLS roles found"
                )
                _apply_model_definition({ds_id: model_definition}, out, TMDL_SOURCE)
                for role in model_definition["roles"]:
                    permissions = role["table_permissions"] or [{"table": None, "expression": None}]
                    out["dataset_roles"].extend(
                        {"Dataset ID": ds_id, "Role Name": role["name"], "Model Permission": role["model_permission"],
                         "Table Name": permission["table"], "Table Permission": permission["expression"],
                         "Metadata Source": f"{TMDL_SOURCE}: {permission['definition_file']}",
                         "Definition File": permission["definition_file"]}
                        for permission in permissions
                    )
                _status(
                    out, "Dataset", ds_id, ds.get("name"), "DAX & M (TMDL)", "Succeeded",
                    TMDL_SOURCE, role_statuses[ds_id],
                )
            except Exception as exc:
                role_statuses[ds_id] = (
                    "Not Accessible" if "-> 401:" in str(exc) or "-> 403:" in str(exc)
                    else "Extraction failed"
                )
                out["errors"].append({"Object Type": "RLS Definition", "Object ID": ds_id, "Error": str(exc)})
                _status(out, "Dataset", ds_id, ds.get("name"), "DAX & M (TMDL)",
                        "Unavailable" if role_statuses[ds_id] == "Not Accessible" else "Failed",
                        TMDL_SOURCE, str(exc))
            _bump()

        for ds in datasets:
            ds_id = ds["id"]
            schedule = refresh_schedules.get(ds_id, {})
            datasource_rows = [row for row in out["dataset_datasources"] if row["Dataset ID"] == ds_id]
            roles = role_definitions.get(ds_id)
            related_reports = [r for r in reports if r.get("datasetId") == ds_id]
            out["models"].append({
                "Dataset ID": ds_id, "Model Name": ds.get("name"),
                "Model Owner": "Not exposed by Power BI REST API",
                "Owner Metadata Source": "Power BI REST API (owner is not present in the dataset response)",
                "Model Creator": ds.get("configuredBy") or "N/A",
                "Refresh Enabled": schedule.get("enabled"),
                "Refresh Days": ", ".join(map(str, schedule["days"])) if isinstance(schedule.get("days"), list) else None,
                "Refresh Times": ", ".join(map(str, schedule["times"])) if isinstance(schedule.get("times"), list) else None,
                "Refresh Time Zone": schedule.get("localTimeZoneId"),
                "Legacy Refresh Timing": ds.get("refreshTiming"),
                "Refresh Schedule Status": refresh_statuses.get(ds_id, "Extraction failed"),
                "Refresh Metadata Source": (
                    f"GET {base}/datasets"
                    if refresh_statuses.get(ds_id) == "Not applicable"
                    else f"GET {base}/datasets/{ds_id}/refreshSchedule"
                ),
                "RLS Status": role_statuses.get(ds_id, "Extraction failed"),
                "RLS Roles": (
                    json.dumps(roles, ensure_ascii=False)
                    if roles is not None else role_statuses.get(ds_id, "Extraction failed")
                ),
                "RLS Assignments": (
                    "Not exposed by the available Power BI APIs; dataset users are access grants, not RLS memberships"
                ),
                "RLS Assignments Status": "Not exposed by the available Power BI APIs",
                "RLS Assignments Metadata Source": (
                    "GET /groups/{groupId}/datasets/{datasetId}/users returns dataset access rights, "
                    "not RLS role membership"
                ),
                "RLS Metadata Source": (
                    f"{TMDL_SOURCE}: {', '.join(role_definition_files[ds_id])}"
                    if ds_id in role_definition_files and role_definition_files[ds_id]
                    else f"{TMDL_SOURCE}: no role definition file returned"
                    if ds_id in role_definition_files
                    else f"POST {FABRIC_API}/workspaces/{workspace_id}/semanticModels/{ds_id}/getDefinition "
                         "(retrieval failed; see extraction status)"
                ),
                "Datasources": json.dumps([
                    {"Type": row.get("Datasource Type"), "ID": row.get("Datasource ID"),
                     "Gateway ID": row.get("Gateway ID"), "Connection Details": row.get("Connection Details")}
                    for row in datasource_rows
                ], ensure_ascii=False),
                "Datasource Status": datasource_statuses.get(ds_id, "Not Accessible"),
                "Datasource Metadata Source": f"GET {base}/datasets/{ds_id}/datasources",
                "Number of Reports": len(related_reports),
                "Connected Workspace": workspace_name or "N/A", "Workspace ID": workspace_id,
                "Metadata Source": f"GET {base}/datasets",
            })

        if datasets:
            try:
                _apply_model_definition(_scan_workspace(session, workspace_id), out, "Scanner API")
                _status(out, "Workspace", workspace_id, None, "Sources & DAX (scanner)", "Succeeded", "Scanner API")
            except Exception as exc:
                # Optional enrichment: needs admin rights most connections won't have, so not an error.
                _status(out, "Workspace", workspace_id, None, "Sources & DAX (scanner)", "Unavailable", "Scanner API",
                        str(exc))

    reports_by_id = {row["Report ID"]: row for row in out["reports"]}
    pages_by_id = {(row["Report ID"], row["Page Name"]): row for row in out["report_pages"]}
    pages_by_report: dict[str, list[dict]] = {}
    for page in out["report_pages"]:
        pages_by_report.setdefault(page.get("Report ID"), []).append(page)
    page_status_by_report = {
        row["Object ID"]: row["Status"]
        for row in out["extraction_status"]
        if row.get("Object Type") == "Report" and row.get("Step") == "Pages"
    }
    for report in out["reports"]:
        report_id = report["Report ID"]
        if report.get("Report Type") == "PaginatedReport":
            report["No. of Pages"] = "N/A (paginated report pages are not exposed by this API)"
            report["Page Count Status"] = "Not available"
            continue
        pages = pages_by_report.get(report_id, [])
        page_status = page_status_by_report.get(report_id)
        if page_status == "Succeeded":
            report["No. of Pages"] = len(pages)
            report["Page Count Status"] = "Successfully extracted"
        elif page_status in {"Failed", "Unavailable"}:
            if pages:
                report["No. of Pages"] = len(pages)
                report["Page Count Status"] = "Partially extracted"
            else:
                report["No. of Pages"] = "Not Accessible"
                report["Page Count Status"] = "Failed"
        elif pages:
            report["No. of Pages"] = len(pages)
            report["Page Count Status"] = "Partially extracted (status unavailable)"
        sources = list(dict.fromkeys(row.get("Metadata Source") for row in pages if row.get("Metadata Source")))
        if sources:
            report["Page Count Metadata Source"] = " + ".join(sources)
    for sheet in ("report_pages", "visuals", "visual_sorts", "visual_formatting", "visual_conditional_formats",
                  "field_usage", "report_measures"):
        for row in out[sheet]:
            report = reports_by_id.get(row.get("Report ID"), {})
            row.setdefault("Report Name", report.get("Report Name"))
            row.setdefault("Dataset ID", report.get("Dataset ID"))
            row.setdefault("Semantic Model", report.get("Semantic Model"))
            page = pages_by_id.get((row.get("Report ID"), row.get("Page Name")), {})
            if row.get("Page Name") is not None:
                row.setdefault("Page ID", page.get("Page ID") or row.get("Page Name"))
                row.setdefault("Page Display Name", page.get("Display Name"))
    reports_by_id = {row["Report ID"]: row for row in out["reports"]}
    datasets_by_id = {row["Dataset ID"]: row for row in out["datasets"]}
    for tile in out["dashboard_tiles"]:
        report = reports_by_id.get(tile.get("Report ID"), {})
        dataset_id = tile.get("Dataset ID") or report.get("Dataset ID")
        dataset = datasets_by_id.get(dataset_id, {})
        tile.setdefault("Report Name", report.get("Report Name"))
        tile["Dataset ID"] = dataset_id
        tile.setdefault("Semantic Model", dataset.get("Dataset Name"))
        tile.setdefault("Dashboard Name", next(
            (row.get("Dashboard Name") for row in out["dashboards"]
             if row.get("Dashboard ID") == tile.get("Dashboard ID")), None
        ))
    _apply_dataset_level_sources(out)
    _build_expression_references(out)
    _build_lineage(out)
    return out
