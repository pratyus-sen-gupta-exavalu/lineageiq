import logging

import requests
from mstrio.connection import Connection

from .constants import _REQUEST_TIMEOUT

_logger = logging.getLogger(__name__)

_ELEMENTS_TARGET_TYPES = {12: "attribute"}
_ELEMENTS_PAGE_SIZE = 200
_ELEMENTS_MAX_PAGES = 10
_ELEMENTS_MAX_ATTEMPTS = 3


def _fetch_elements_page(conn: Connection, dossier_id: str, instance_id: str, source_id: str, target_type: str, offset: int):
    base = conn.base_url.rstrip("/")
    last_error: str | None = None
    for attempt in range(_ELEMENTS_MAX_ATTEMPTS):
        try:
            r = conn._session.get(
                f"{base}/api/dossiers/{dossier_id}/instances/{instance_id}/elements",
                params={
                    "targetObjectId": source_id, "targetObjectType": target_type,
                    "offset": offset, "limit": _ELEMENTS_PAGE_SIZE,
                },
                timeout=_REQUEST_TIMEOUT,
            )
        except requests.exceptions.RequestException as e:
            last_error = str(e)
            continue
        if r.status_code == 200:
            return r.json(), None
        last_error = f"HTTP {r.status_code}"
    return None, last_error


def get_dossier_filter_elements(
    conn: Connection, dossier_id: str, instance_id: str, source_id: str, source_type: int,
) -> tuple[list[dict], bool]:
    """
    Returns (elements, fetch_ok). fetch_ok distinguishes "confirmed N
    elements" (including a confirmed 0, e.g. a filter type this endpoint
    doesn't support) from "a page fetch failed after retries" -- the
    caller must not treat the latter as "this filter has zero options",
    since this environment has been observed to intermittently time out
    mid-run; overwriting a previously-stored option list with an empty
    one from a failed fetch would silently destroy real data.
    """
    target_type = _ELEMENTS_TARGET_TYPES.get(source_type)
    if not target_type or not source_id:
        return [], True
    elements: list[dict] = []
    for page in range(_ELEMENTS_MAX_PAGES):
        batch, error = _fetch_elements_page(conn, dossier_id, instance_id, source_id, target_type, page * _ELEMENTS_PAGE_SIZE)
        if error is not None:
            _logger.warning(
                "MicroStrategy extraction: filter elements fetch failed for dossier %s, object %s, page %d: %s",
                dossier_id, source_id, page, error,
            )
            return elements, False
        if not isinstance(batch, list) or not batch:
            break
        elements.extend({"id": e.get("id"), "name": e.get("name")} for e in batch)
        if len(batch) < _ELEMENTS_PAGE_SIZE:
            break
    return elements, True


def get_filter_definition_text(conn: Connection, filter_id: str, project_id: str) -> str | None:
    """
    Fetches a saved Filter object's own qualification expression via
    MicroStrategy's Model API (GET /api/model/filters/{id}) and returns
    its human-readable text (e.g. "Year = 2024" or a compound AND/OR
    condition) -- confirmed present in this environment's mstrio SDK
    (mstrio.api.filters.get_filter / mstrio.modeling.filter.Filter).

    This is distinct from get_dossier_filter_elements: that endpoint
    lists an attribute's *selectable options*; this one is the actual
    boolean logic behind a chapter/page filter whose source is a saved
    Filter object rather than a plain attribute, which the elements
    endpoint doesn't support (see _ELEMENTS_TARGET_TYPES) and which
    doesn't otherwise appear anywhere in the dossier definition. Returns
    None on any failure (including "not a Filter object", a 404) so the
    caller can keep whatever it already had.
    """
    if not filter_id:
        return None
    base = conn.base_url.rstrip("/")
    try:
        r = conn._session.get(
            f"{base}/api/model/filters/{filter_id}",
            headers={"X-MSTR-ProjectID": project_id},
            params={"showExpressionAs": "tree"},
            timeout=_REQUEST_TIMEOUT,
        )
    except requests.exceptions.RequestException as e:
        _logger.warning(
            "MicroStrategy extraction: filter definition fetch failed for %s: %s", filter_id, e,
        )
        return None
    if r.status_code != 200:
        return None
    text = ((r.json().get("qualification") or {}).get("text") or "").strip()
    return text or None


def _selector_support_value(filter_entry: dict) -> str:
    raw = filter_entry.get("raw") or {}
    summary = (raw.get("summary") or "").strip()
    if summary:
        return summary
    formatted = format_filter_expression((raw.get("currentSelection") or {}).get("expression"))
    if formatted:
        return formatted
    selected = [s for s in (filter_entry.get("selected_elements") or []) if s]
    if selected:
        return ", ".join(str(s) for s in selected)
    return filter_entry.get("source_definition_text") or ""


def format_filter_expression(node) -> str:
    if not node:
        return ""
    if isinstance(node, list):
        parts = [format_filter_expression(n) for n in node]
        return "; ".join(p for p in parts if p)
    if not isinstance(node, dict):
        return str(node)

    if node.get("elements"):
        names = [e.get("name") or e.get("id") for e in node["elements"] if isinstance(e, dict)]
        joined = ", ".join(n for n in names if n)
        return f"({joined})" if len(names) > 1 else joined
    if "operator" in node and "operands" in node:
        operand_strs = []
        for o in node["operands"] or []:
            formatted = format_filter_expression(o)
            if not formatted:
                continue
            if isinstance(o, dict) and "operator" in o and "operands" in o:
                formatted = f"({formatted})"
            operand_strs.append(formatted)
        return f" {node['operator']} ".join(operand_strs) if operand_strs else ""
    if node.get("name"):
        return str(node["name"])
    if node.get("value") is not None:
        return str(node["value"])
    return ""


def _filter_is_active(filter_entry: dict) -> bool:
    raw = filter_entry.get("raw") or {}
    selection = raw.get("currentSelection") or {}
    if selection.get("selectionStatus") != "included":
        return False
    if selection.get("allSelected"):
        return False
    return bool(selection.get("expression") or selection.get("elements") or selection.get("values"))


def _filter_scope_label(filter_entry: dict, viz_total: int) -> str:
    targets = filter_entry.get("targets") or []
    if not targets:
        return "applies to no visualizations"
    if len(targets) >= viz_total > 0:
        return f"applies to all {viz_total} visualization(s)"
    return f"applies to {len(targets)} of {viz_total} visualization(s)"


def _active_filters_summary(filters: list[dict], viz_total: int, viz_key: str | None = None) -> str:
    parts = []
    for f in filters:
        if not _filter_is_active(f):
            continue
        if viz_key is not None and viz_key not in (f.get("targets") or []):
            continue
        value = _selector_support_value(f)
        scope = _filter_scope_label(f, viz_total)
        label = f"{f.get('name')} = {value}" if value else (f.get("name") or "?")
        parts.append(f"{label} ({scope})")
    return "; ".join(parts)


def parse_dossier_filter(raw: dict, scope: str, chapter_key: str | None, page_key: str | None) -> dict:
    source = raw.get("source") or {}
    selection = raw.get("currentSelection") or {}
    elements = selection.get("elements") or []
    return {
        "key": raw.get("key"), "scope": scope, "chapter_key": chapter_key, "page_key": page_key,
        "name": raw.get("name"), "selector_type": raw.get("selectorType") or raw.get("type"),
        "display_style": raw.get("displayStyle"),
        "source_id": source.get("id"), "source_name": source.get("name"), "source_type": source.get("type"),
        "multi_select": raw.get("multiSelectionAllowed"), "has_all_option": raw.get("hasAllOption"),
        "selection_status": selection.get("selectionStatus"),
        "selected_elements": [e.get("name") or e.get("id") for e in elements if isinstance(e, dict)],
        "targets": [t.get("key") for t in raw.get("targets", []) or [] if t.get("key")],
        "raw": raw,
    }


# MicroStrategy form data types (a dataset attribute's forms[].dataType /
# a metric's dataType -- "date", "Int64", "double", ...), lowercased.
DATE_DATA_TYPES = frozenset({"date", "time", "timestamp", "datetime"})
NUMERIC_DATA_TYPES = frozenset({
    "integer", "int64", "long", "short", "double", "float", "real", "numeric", "decimal", "bigdecimal",
})


def filter_control_type(selector_type: str | None, display_style: str | None, data_type: str | None) -> str:
    """
    The control a MicroStrategy selector presents, normalized for migration:
    "date_range" for a qualification on a date (MicroStrategy shows start /
    end date pickers), "numeric_range" for one on a number or a metric,
    "text_qualification" for any other attribute qualification, else the
    element list's own display style ("combo_box", "check_boxes", ...).
    """
    selector = (selector_type or "").lower()
    dtype = (data_type or "").lower()
    if selector in ("attribute_qualification", "metric_qualification") and dtype in DATE_DATA_TYPES:
        return "date_range"
    if selector == "metric_qualification" or (selector == "attribute_qualification" and dtype in NUMERIC_DATA_TYPES):
        return "numeric_range"
    if selector == "attribute_qualification":
        return "text_qualification"
    return (display_style or selector or "unknown").lower()
