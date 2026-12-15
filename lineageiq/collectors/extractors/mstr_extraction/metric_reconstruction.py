import re

from mstrio.connection import Connection

from ..formula_reconstruction import reconstruct_formulas_from_sample

from .common import _post_instance
from .constants import NA_NOT_EXPOSED, _EMBEDDED_DERIVED_METRIC_NOTE, _FORMULA_NOT_FOUND, _REQUEST_TIMEOUT, _UNCACHED


def _reconstruct_unresolved_derived_metrics(metrics: list[dict], raw_rows: list[list]) -> None:
    sample = raw_rows[:25]
    unresolved_names = [
        m.get("name") for m in metrics
        if m.get("derived") and m.get("formula") == _EMBEDDED_DERIVED_METRIC_NOTE and m.get("name")
    ]
    if not unresolved_names or len(sample) < 2:
        return

    results = reconstruct_formulas_from_sample(metrics, sample, unresolved_names)
    by_name = {r["metric_name"]: r for r in results}
    for m in metrics:
        result = by_name.get(m.get("name"))
        if result and result["status"] == "exact":
            m["formula"] = result["formula"]
            m["table"] = NA_NOT_EXPOSED
            m["column"] = NA_NOT_EXPOSED


def get_cube_available_metrics(conn: Connection, dataset_id: str, cache: dict) -> list[dict]:
    key = (dataset_id or "").upper()
    if key in cache:
        return cache[key]
    base = conn.base_url.rstrip("/")
    r = conn._session.get(f"{base}/api/v2/cubes/{dataset_id}", timeout=_REQUEST_TIMEOUT)
    metrics = []
    if r.status_code == 200:
        metrics = r.json().get("definition", {}).get("availableObjects", {}).get("metrics", []) or []
    cache[key] = metrics
    return metrics


def get_cube_available_attributes(conn: Connection, dataset_id: str, cache: dict) -> list[dict]:
    key = ("__attrs__", (dataset_id or "").upper())
    if key in cache:
        return cache[key]
    base = conn.base_url.rstrip("/")
    r = conn._session.get(f"{base}/api/v2/cubes/{dataset_id}", timeout=_REQUEST_TIMEOUT)
    attrs = []
    if r.status_code == 200:
        attrs = r.json().get("definition", {}).get("availableObjects", {}).get("attributes", []) or []
    cache[key] = attrs
    return attrs


def _row_attribute_values(grid: dict, data: dict) -> list[tuple] | None:
    row_attrs = grid.get("rows", []) or []
    if not row_attrs:
        return None
    header_rows = data.get("headers", {}).get("rows", []) or []
    values = []
    for idx_tuple in header_rows:
        key = []
        for attr, idx in zip(row_attrs, idx_tuple):
            elements = attr.get("elements", []) or []
            if not isinstance(idx, int) or idx >= len(elements):
                return None
            form_values = elements[idx].get("formValues") or []
            key.append(form_values[0] if form_values else None)
        values.append(tuple(key))
    return values


def _reconstruct_via_dataset_metrics(
    conn: Connection, metrics: list[dict], raw_rows: list[list], attribute_ids: list[str], dataset_id: str,
    dataset_metrics_cache: dict, row_attr_values: list[tuple] | None = None,
) -> None:
    unresolved_names = [
        m.get("name") for m in metrics
        if m.get("derived") and m.get("formula") == _EMBEDDED_DERIVED_METRIC_NOTE and m.get("name")
    ]
    if not unresolved_names or not attribute_ids or not dataset_id:
        return

    ds_key = (dataset_id or "").upper()
    to_attempt = []
    for name in unresolved_names:
        cached = dataset_metrics_cache.get(("__formula__", ds_key, name), _UNCACHED)
        if cached is _UNCACHED:
            to_attempt.append(name)
        elif cached is not _FORMULA_NOT_FOUND:
            m = next((mm for mm in metrics if mm.get("name") == name), None)
            if m is not None:
                m["formula"] = cached
                m["table"] = NA_NOT_EXPOSED
                m["column"] = NA_NOT_EXPOSED
    if not to_attempt:
        return

    sample = raw_rows[:25]
    if len(sample) < 2:
        return

    join_metric = next((m for m in metrics if m.get("id") and not m.get("derived")), None)
    join_vals: list[float] | None = None
    if join_metric is not None:
        by_name = {m["name"]: i for i, m in enumerate(metrics) if m.get("name")}
        join_idx = by_name.get(join_metric["name"])
        if join_idx is not None:
            try:
                join_vals = [float(row[join_idx]) for row in sample]
            except (TypeError, ValueError, IndexError):
                join_vals = None

    sample_attr_keys = (
        row_attr_values[: len(sample)]
        if row_attr_values and len(row_attr_values) >= len(sample)
        else None
    )
    if join_vals is None and sample_attr_keys is None:
        return

    on_grid_ids = {m["id"] for m in metrics if m.get("id")}
    candidates = [m for m in get_cube_available_metrics(conn, dataset_id, dataset_metrics_cache)
                  if m.get("id") and m["id"] not in on_grid_ids][:40]
    if not candidates:
        return

    base = conn.base_url.rstrip("/")
    requested_metrics = ([{"id": join_metric["id"]}] if join_metric is not None else []) + [
        {"id": c["id"]} for c in candidates
    ]
    body = {
        "requestedObjects": {
            "attributes": [{"id": aid} for aid in attribute_ids],
            "metrics": requested_metrics,
        }
    }
    r = _post_instance(conn._session, f"{base}/api/v2/cubes/{dataset_id}/instances", json=body)
    if r.status_code not in (200, 201):
        return
    supp = r.json()
    supp_grid = supp.get("definition", {}).get("grid", {}) or {}
    supp_metric_units = supp_grid.get("columns", [{}])[0].get("elements", []) if supp_grid.get("columns") else []
    supp_names = [u.get("name") for u in supp_metric_units]
    supp_raw = supp.get("data", {}).get("metricValues", {}).get("raw", []) or []

    aligned_rows: list[list] | None = None

    if join_vals is not None and join_metric["name"] in supp_names:
        supp_join_idx = supp_names.index(join_metric["name"])
        row_for_join_value: dict[float, list] = {}
        ambiguous = False
        for supp_row in supp_raw:
            try:
                jv = float(supp_row[supp_join_idx])
            except (TypeError, ValueError, IndexError):
                continue
            if jv in row_for_join_value:
                ambiguous = True
                break
            row_for_join_value[jv] = supp_row
        if not ambiguous:
            rows: list[list] | None = []
            for jv in join_vals:
                match = row_for_join_value.get(jv)
                if match is None:
                    rows = None
                    break
                rows.append(match)
            aligned_rows = rows

    if aligned_rows is None and sample_attr_keys is not None:
        supp_attr_values = _row_attribute_values(supp_grid, supp.get("data", {}))
        if supp_attr_values is not None:
            row_for_key: dict[tuple, list] = {}
            ambiguous = False
            for key, supp_row in zip(supp_attr_values, supp_raw):
                if key in row_for_key:
                    ambiguous = True
                    break
                row_for_key[key] = supp_row
            if not ambiguous:
                rows = []
                for key in sample_attr_keys:
                    match = row_for_key.get(key)
                    if match is None:
                        rows = None
                        break
                    rows.append(match)
                aligned_rows = rows

    if not aligned_rows:
        return

    extra_columns: dict[str, list[float]] = {}
    for i, name in enumerate(supp_names):
        if join_metric is not None and name == join_metric["name"]:
            continue
        try:
            extra_columns[name] = [float(row[i]) for row in aligned_rows]
        except (TypeError, ValueError, IndexError):
            continue
    if not extra_columns:
        return

    results = reconstruct_formulas_from_sample(metrics, sample, to_attempt, extra_columns=extra_columns)
    by_result_name = {r["metric_name"]: r for r in results}
    for name in to_attempt:
        result = by_result_name.get(name)
        if result and result["status"] == "exact":
            dataset_metrics_cache[("__formula__", ds_key, name)] = result["formula"]
            m = next((mm for mm in metrics if mm.get("name") == name), None)
            if m is not None:
                m["formula"] = result["formula"]
                m["table"] = NA_NOT_EXPOSED
                m["column"] = NA_NOT_EXPOSED
        else:
            dataset_metrics_cache[("__formula__", ds_key, name)] = _FORMULA_NOT_FOUND


def _reconstruct_via_indicator_attributes(
    conn: Connection, metrics: list[dict], raw_rows: list[list], dataset_id: str, dataset_metrics_cache: dict,
) -> None:
    unresolved_names = [
        m.get("name") for m in metrics
        if m.get("derived") and m.get("formula") == _EMBEDDED_DERIVED_METRIC_NOTE and m.get("name")
    ]
    if not unresolved_names or not dataset_id or len(raw_rows) != 1:
        return

    ds_key = (dataset_id or "").upper()
    to_attempt = []
    for name in unresolved_names:
        cached = dataset_metrics_cache.get(("__formula_indicator__", ds_key, name), _UNCACHED)
        if cached is _UNCACHED:
            to_attempt.append(name)
        elif cached is not _FORMULA_NOT_FOUND:
            m = next((mm for mm in metrics if mm.get("name") == name), None)
            if m is not None:
                m["formula"], m["table"], m["column"] = cached
    if not to_attempt:
        return

    row_count_metrics = [
        c for c in get_cube_available_metrics(conn, dataset_id, dataset_metrics_cache)
        if (c.get("name") or "").startswith("Row Count - ") and c.get("id")
    ]
    numeric_attrs = [
        a for a in get_cube_available_attributes(conn, dataset_id, dataset_metrics_cache)
        if a.get("id") and a.get("forms") and a["forms"][0].get("baseFormType") == "number"
        and not (a.get("name") or "").lower().endswith("id")
    ]
    if not row_count_metrics or not numeric_attrs:
        return

    base = conn.base_url.rstrip("/")
    _MAX_DISTINCT = 8

    def _table_total(rc: dict) -> float | None:
        cache_key = ("__rowcount_total__", ds_key, rc["id"])
        cached = dataset_metrics_cache.get(cache_key, _UNCACHED)
        if cached is not _UNCACHED:
            return cached
        body = {"requestedObjects": {"attributes": [], "metrics": [{"id": rc["id"]}]}}
        resp = _post_instance(conn._session, f"{base}/api/v2/cubes/{dataset_id}/instances", json=body)
        total = None
        if resp.status_code in (200, 201):
            raw = resp.json().get("data", {}).get("metricValues", {}).get("raw", [])
            try:
                total = float(raw[0][0])
            except (TypeError, ValueError, IndexError):
                total = None
        dataset_metrics_cache[cache_key] = total
        return total

    extra_columns: dict[str, list[float]] = {}
    label_table: dict[str, str] = {}
    label_column: dict[str, str] = {}
    for attr in numeric_attrs:
        for rc in row_count_metrics:
            total = _table_total(rc)
            if total is None:
                continue
            body = {"requestedObjects": {"attributes": [{"id": attr["id"]}], "metrics": [{"id": rc["id"]}]}}
            resp = _post_instance(conn._session, f"{base}/api/v2/cubes/{dataset_id}/instances", json=body)
            if resp.status_code not in (200, 201):
                continue
            supp = resp.json()
            grid = supp.get("definition", {}).get("grid", {}) or {}
            rows_def = grid.get("rows", []) or []
            headers = supp.get("data", {}).get("headers", {}).get("rows", []) or []
            supp_raw = supp.get("data", {}).get("metricValues", {}).get("raw", []) or []
            if not rows_def or not headers or len(headers) > _MAX_DISTINCT:
                continue
            elements = rows_def[0].get("elements", []) or []
            per_value: dict[str, float] = {}
            ok = True
            for idx_tuple, row in zip(headers, supp_raw):
                pos = idx_tuple[0] if idx_tuple else None
                if not isinstance(pos, int) or pos >= len(elements):
                    ok = False
                    break
                form_values = elements[pos].get("formValues") or []
                value = form_values[0] if form_values else None
                if value is None:
                    ok = False
                    break
                try:
                    count = float(row[0])
                except (TypeError, ValueError, IndexError):
                    ok = False
                    break
                per_value[value] = per_value.get(value, 0.0) + count
            if not ok or not per_value:
                continue
            if abs(sum(per_value.values()) - total) > max(abs(total), 1.0) * 1e-6:
                continue
            is_binary_indicator = len(per_value) == 2 and "0" in per_value
            if is_binary_indicator:
                del per_value["0"]
            table_name = (rc.get("name") or "")[len("Row Count - "):]
            for value, count in per_value.items():
                col = (attr.get("name") or "").lower()
                label = f"SUM({col})" if is_binary_indicator and value == "1" else f"{attr.get('name')}={value}"
                extra_columns.setdefault(label, [count])
                label_table.setdefault(label, table_name)
                label_column.setdefault(label, col)
            break

    if not extra_columns:
        for name in to_attempt:
            dataset_metrics_cache[("__formula_indicator__", ds_key, name)] = _FORMULA_NOT_FOUND
        return

    results = reconstruct_formulas_from_sample(metrics, raw_rows, to_attempt, extra_columns=extra_columns, min_rows=1)
    by_result_name = {r["metric_name"]: r for r in results}
    for name in to_attempt:
        result = by_result_name.get(name)
        if result and result["status"] == "exact":
            formula = result["formula"]
            ref_labels = [label for label in re.findall(r"\[([^\[\]]+)\]", formula) if label in label_table]
            referenced_tables = sorted({label_table[label] for label in ref_labels})
            referenced_columns = sorted({label_column[label] for label in ref_labels})
            table = ", ".join(referenced_tables) if referenced_tables else NA_NOT_EXPOSED
            column = ", ".join(referenced_columns) if referenced_columns else NA_NOT_EXPOSED
            dataset_metrics_cache[("__formula_indicator__", ds_key, name)] = (formula, table, column)
            m = next((mm for mm in metrics if mm.get("name") == name), None)
            if m is not None:
                m["formula"] = formula
                m["table"] = table
                m["column"] = column
        else:
            dataset_metrics_cache[("__formula_indicator__", ds_key, name)] = _FORMULA_NOT_FOUND
