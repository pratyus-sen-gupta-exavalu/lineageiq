import re


def flatten_compound_grid(payload: dict) -> tuple[dict, str | None]:
    """
    A compound grid's visualization response (definition.grid.columnSets +
    data.headers.columnSets + data.metricValues.columnSets) reshaped into
    the plain grid shape every other reader here expects (grid.columns,
    headers.columns, metricValues.raw), or the payload unchanged with the
    reason it can't be.

    Every column set shares the grid's rows, so the sets are one table
    side by side: a single set IS a plain grid (confirmed live: "Policy
    Count by Year Month" on "Policy Detail Dashboard" -- Year x Month rows,
    one PolicyCount column set), and several metric-only sets are one grid
    whose metrics are all of theirs, in order. Sets that also carry column
    attributes each cross their metrics with different headers, which one
    Tableau table can't hold.
    """
    definition = payload.get("definition") or {}
    grid = definition.get("grid") or {}
    sets = grid.get("columnSets")
    if not sets:
        return payload, None
    data = payload.get("data") or {}
    headers = data.get("headers") or {}
    header_sets = headers.get("columnSets") or []
    value_sets = (data.get("metricValues") or {}).get("columnSets") or []

    flat_grid = {k: v for k, v in grid.items() if k != "columnSets"}
    flat_grid["metricsPosition"] = sets[0].get("metricsPosition") or grid.get("metricsPosition")
    flat_grid["sorting"] = sets[0].get("sorting") or grid.get("sorting") or {}
    flat_grid["thresholds"] = [t for s in sets for t in s.get("thresholds") or []]
    if len(sets) == 1:
        flat_grid["columns"] = sets[0].get("columns") or []
        flat_headers = {**headers, "columns": header_sets[0] if header_sets else []}
        flat_values = {k: v for k, v in (value_sets[0] if value_sets else {}).items()}
    else:
        if any(u.get("type") != "templateMetrics" for s in sets for u in s.get("columns") or []):
            return payload, "compound grid whose column sets each carry their own column attributes — no single-table equivalent"
        elements = [m for s in sets for u in s.get("columns") or [] for m in u.get("elements") or []]
        flat_grid["columns"] = [{"name": "Metrics", "id": "00000000000000000000000000000000",
                                 "type": "templateMetrics", "elements": elements}]
        flat_grid["metricsPosition"] = {"axis": "columns", "index": 0}
        n_rows = max((len(v.get("raw") or []) for v in value_sets), default=0)
        flat_values = {
            key: [[cell for v in value_sets for cell in ((v.get(key) or [])[r] if r < len(v.get(key) or []) else [])]
                  for r in range(n_rows)]
            for key in ("raw", "formatted", "extras")
        }
        flat_headers = {**headers, "columns": [list(range(len(elements)))]}
    flat_headers.pop("columnSets", None)
    flat_data = {**data, "headers": flat_headers, "metricValues": flat_values}
    return {**payload, "definition": {**definition, "grid": flat_grid}, "data": flat_data}, None


def parse_grid(grid: dict) -> tuple[list, list]:
    units = (grid.get("rows", []) or []) + (grid.get("columns", []) or [])
    attributes = []
    metrics = []
    for u in units:
        if u.get("type") == "attribute":
            attributes.append({"name": u.get("name"), "id": u.get("id")})
        elif u.get("type") == "templateMetrics":
            for m in u.get("elements", []) or []:
                metrics.append({
                    "name": m.get("name"),
                    "id": m.get("id"),
                    "derived": bool(m.get("derived")),
                    "dataType": m.get("dataType"),
                })
    return attributes, metrics


def parse_grid_units(grid: dict) -> list[dict]:
    units: list[dict] = []
    for axis in ("rows", "columns"):
        for position, u in enumerate(grid.get(axis, []) or []):
            if u.get("type") == "attribute":
                units.append({
                    "id": u.get("id"), "name": u.get("name"), "type": "attribute",
                    "axis": axis, "position": position,
                    # The attribute's ID form type ("date", "integer", ...) -- the
                    # grid carries it on every attribute unit (confirmed live).
                    "data_type": ((u.get("forms") or [{}])[0] or {}).get("dataType"),
                    "number_format": None, "number_format_category": None, "decimal_places": None,
                })
            elif u.get("type") == "templateMetrics":
                for m in u.get("elements", []) or []:
                    nf = m.get("numberFormatting") or {}
                    units.append({
                        "id": m.get("id"), "name": m.get("name"), "type": "metric",
                        "axis": axis, "position": position, "data_type": m.get("dataType"),
                        "number_format": nf.get("formatString"),
                        "number_format_category": nf.get("category"),
                        "decimal_places": nf.get("decimalPlaces"),
                    })
    return units


def parse_grid_sorts(grid: dict) -> list[dict]:
    sorts: list[dict] = []
    sorting = grid.get("sorting") or {}
    for axis in ("rows", "columns"):
        for s in sorting.get(axis, []) or []:
            obj = s.get("metric") or s.get("attribute") or {}
            if not obj.get("id"):
                continue
            sorts.append({
                "axis": axis, "type": s.get("type"),
                "object_id": obj.get("id"), "object_name": obj.get("name"),
                "form_name": (s.get("form") or {}).get("name"),
                "order": s.get("order"),
            })
    return sorts


def parse_grid_thresholds(grid: dict) -> list[dict]:
    out = []
    for t in grid.get("thresholds", []) or []:
        fmt = t.get("format") or {}
        out.append({
            "id": t.get("id"), "name": t.get("name"), "type": t.get("type"),
            "condition": t.get("condition"), "background_color": fmt.get("background-color"),
            "format": fmt,
        })
    return out


def _page_visualizations(page: dict) -> list[dict]:
    found = [dict(vz, panel_stack_key=None, panel_stack_name=None, panel_key=None, panel_name=None)
             for vz in page.get("visualizations", []) or []]

    def walk(stacks: list) -> None:
        for stack in stacks or []:
            for panel in stack.get("panels", []) or []:
                for vz in panel.get("visualizations", []) or []:
                    found.append(dict(
                        vz, panel_stack_key=stack.get("key"), panel_stack_name=stack.get("name"),
                        panel_key=panel.get("key"), panel_name=panel.get("name"),
                    ))
                walk(panel.get("panelStacks"))

    walk(page.get("panelStacks"))
    return found


def _dataset_object_ids(ds: dict) -> set[str]:
    ids = {(a.get("id") or "").upper() for a in ds.get("availableObjects", []) or []}
    for axis in ("rows", "columns", "pageBy"):
        for u in ds.get(axis, []) or []:
            ids.add((u.get("id") or "").upper())
            for e in u.get("elements", []) or []:
                if e.get("type") == "metric":
                    ids.add((e.get("id") or "").upper())
    ids.discard("")
    return ids


_QUERY_FROM_RE = re.compile(r"^from\s+(.+?)\s*$", re.MULTILINE)


def resolve_visualization_dataset(
    datasets: list[dict], query_details: str, unit_ids: list[str]
) -> tuple[str | None, str | None, str | None]:
    by_name: dict[str, list[dict]] = {}
    for ds in datasets:
        by_name.setdefault((ds.get("name") or "").strip(), []).append(ds)
    for from_text in _QUERY_FROM_RE.findall(query_details or ""):
        matches = by_name.get(from_text.strip(), [])
        if len(matches) == 1:
            return matches[0]["id"], matches[0]["name"], "query_details"

    wanted = {(i or "").upper() for i in unit_ids if i}
    if wanted:
        covering = [ds for ds in datasets if wanted <= set(ds.get("object_ids") or [])]
        if len(covering) == 1:
            return covering[0]["id"], covering[0]["name"], "field_coverage"

    if len(datasets) == 1:
        return datasets[0]["id"], datasets[0]["name"], "single_dataset"
    return None, None, None
