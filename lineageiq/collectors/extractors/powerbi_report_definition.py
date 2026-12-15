"""
Parses a Power BI report's own definition (from GET /reports/{id}/Export,
a .pbix zip) into visuals, the fields each visual uses, filters at every
level, and report-level measures. Power BI's REST API has no visual-level
endpoint, so the definition is the only source for Page → Visual → Field.

Two on-disk formats exist and both are handled:
- PBIR (newer Desktop / web-authored): Report/definition/pages/<page>/
  page.json and visuals/<visual>/visual.json, plain JSON.
- Legacy: one Report/Layout JSON (UTF-16) whose sections/visualContainers
  carry their config and filters as JSON-encoded strings.

Every field reference in either format is the same query-expression shape,
e.g. {"Column": {"Expression": {"SourceRef": {"Entity": "Sales"}},
"Property": "product"}}, resolved by `resolve_field`.
"""
import io
import json
import re
import zipfile

# Power BI's QueryAggregateFunction enum, as used by {"Aggregation": {"Function": n}}.
_AGGREGATIONS = {0: "Sum", 1: "Avg", 2: "Count", 3: "Min", 4: "Max", 5: "CountNonNull", 6: "Median",
                 7: "StandardDeviation", 8: "Variance"}


def resolve_field(expr: dict, aliases: dict[str, str] | None = None) -> dict | None:
    """
    One field reference -> {"Field Kind", "Table Name", "Field Name", "Aggregation"}.
    `aliases` maps a legacy prototypeQuery's Source alias to its Entity.
    """
    if not isinstance(expr, dict):
        return None
    aliases = aliases or {}

    def _entity(source_ref: dict) -> str | None:
        return source_ref.get("Entity") or aliases.get(source_ref.get("Source"))

    for kind in ("Column", "Measure"):
        if kind in expr:
            node = expr[kind]
            inner = node.get("Expression", {})
            if "SourceRef" in inner:
                table = _entity(inner["SourceRef"])
            else:  # Date hierarchy variation: Column over PropertyVariationSource
                pvs = inner.get("PropertyVariationSource", {})
                table = _entity(pvs.get("Expression", {}).get("SourceRef", {}))
            return {"Field Kind": kind, "Table Name": table, "Field Name": node.get("Property"), "Aggregation": None}
    if "Aggregation" in expr:
        inner = resolve_field(expr["Aggregation"].get("Expression", {}), aliases)
        if inner:
            func = expr["Aggregation"].get("Function")
            return {**inner, "Aggregation": _AGGREGATIONS.get(func, str(func))}
    if "HierarchyLevel" in expr:
        node = expr["HierarchyLevel"]
        hierarchy = node.get("Expression", {}).get("Hierarchy", {})
        source = hierarchy.get("Expression", {})
        if "PropertyVariationSource" in source:  # auto date/time: the level is on the date column itself
            pvs = source["PropertyVariationSource"]
            return {"Field Kind": "HierarchyLevel", "Table Name": _entity(pvs.get("Expression", {}).get("SourceRef", {})),
                    "Field Name": pvs.get("Property"), "Aggregation": node.get("Level")}
        return {"Field Kind": "HierarchyLevel", "Table Name": _entity(source.get("SourceRef", {})),
                "Field Name": f"{hierarchy.get('Hierarchy')}.{node.get('Level')}", "Aggregation": None}
    return None


_COMPARISONS = {0: "=", 1: ">", 2: ">=", 3: "<", 4: "<="}
_FILTER_COLS = {"Filter Condition": None, "Is Active": None, "Is Hidden": None, "Is Locked": None,
                "Filter Mode": None, "Filter Values": None}


def _literal_text(value) -> str:
    """A Power BI literal without its DSL quoting/suffix: 'abc' -> abc, 12D -> 12, datetime'2020-01-01' -> 2020-01-01."""
    value = str(value)
    if value.startswith("'") and value.endswith("'"):
        return value[1:-1].replace("''", "'")
    if value.startswith("datetime'"):
        return value[9:-1]
    return value[:-1] if value[-1:] in "LMD" and value[:-1].replace(".", "", 1).lstrip("-").isdigit() else value


def _operand(node: dict, aliases: dict) -> str:
    """A filter operand as text: a field reference as Table.Field, a literal without its DSL quoting."""
    if "Literal" in node:
        return _literal_text(node["Literal"].get("Value"))
    field = resolve_field(node, aliases)
    return f"{field['Table Name']}.{field['Field Name']}" if field else "?"


def condition_text(cond: dict, aliases: dict) -> str:
    """Human-readable form of one filter `Where` condition (In / comparison / Not / And / Or / text match)."""
    if "In" in cond:
        node = cond["In"]
        left = ", ".join(_operand(e, aliases) for e in node.get("Expressions", []))
        values = ["(" + ", ".join(_operand(v, aliases) for v in row) + ")" if len(row) > 1 else _operand(row[0], aliases)
                  for row in node.get("Values", []) if row]
        return f"{left} in [{', '.join(values)}]"
    if "Not" in cond:
        return f"not ({condition_text(cond['Not'].get('Expression', {}), aliases)})"
    for op in ("And", "Or"):
        if op in cond:
            node = cond[op]
            return f"({condition_text(node.get('Left', {}), aliases)} {op.lower()} {condition_text(node.get('Right', {}), aliases)})"
    if "Comparison" in cond:
        node = cond["Comparison"]
        kind = _COMPARISONS.get(node.get("ComparisonKind"), "?")
        return f"{_operand(node.get('Left', {}), aliases)} {kind} {_operand(node.get('Right', {}), aliases)}"
    for op, label in (("Contains", "contains"), ("StartsWith", "starts with"), ("EndsWith", "ends with")):
        if op in cond:
            node = cond[op]
            return f"{_operand(node.get('Left', {}), aliases)} {label} {_operand(node.get('Right', {}), aliases)}"
    return ""


def _selection(where: list, aliases: dict) -> tuple[str | None, list | None]:
    """("include"|"exclude", values) when the whole filter is one `column IN (...)` (optionally negated), else (None, None)."""
    if len(where) != 1:
        return None, None
    cond, mode = where[0].get("Condition", {}), "include"
    if "Not" in cond:
        cond, mode = cond["Not"].get("Expression", {}), "exclude"
    node = cond.get("In")
    if not node or len(node.get("Expressions", [])) != 1 or any(len(row) != 1 for row in node.get("Values", [])):
        return None, None
    return mode, [_operand(row[0], aliases) for row in node.get("Values", [])]


def _filter_state(f: dict, aliases: dict | None) -> dict:
    """Is the filter actually narrowing anything, and to what — a filter with no `Where` is only a field on the pane."""
    body = f.get("filter") or {}
    local = {**(aliases or {}), **{s.get("Name"): s.get("Entity") for s in body.get("From", [])}}
    where = body.get("Where", [])
    text = " and ".join(t for w in where if (t := condition_text(w.get("Condition", {}), local)))
    mode, values = _selection(where, local)
    return {"Filter Condition": text or None, "Is Active": bool(text),
            "Is Hidden": bool(f.get("isHiddenInViewMode")), "Is Locked": bool(f.get("isLockedInViewMode")),
            "Filter Mode": mode, "Filter Values": values}


def _first_field(node, aliases: dict) -> dict | None:
    """The first column/measure reference anywhere inside a filter body."""
    if isinstance(node, dict):
        field = resolve_field(node, aliases) if ("Column" in node or "Measure" in node) else None
        if field:
            return field
        node = list(node.values())
    for child in node if isinstance(node, list) else []:
        if (field := _first_field(child, aliases)):
            return field
    return None


def _slicer_filter(objects: dict | None) -> list:
    """A slicer keeps its current selection in objects.general[].properties.filter.filter, not in filterConfig."""
    for item in (objects or {}).get("general", []):
        body = item.get("properties", {}).get("filter", {}).get("filter")
        if body:
            aliases = {s.get("Name"): s.get("Entity") for s in body.get("From", [])}
            field = _first_field(body.get("Where", []), aliases)
            return [{"name": "slicer selection", "type": "Slicer", "filter": body,
                     "field": {field["Field Kind"]: {"Expression": {"SourceRef": {"Entity": field["Table Name"]}},
                                                     "Property": field["Field Name"]}} if field else {}}]
    return []


def _sort_rows(
    sorts: list, report_id: str, page: str | None, visual_id: str | None, visual_name: str | None,
    aliases: dict | None = None, definition_file: str | None = None,
) -> list[dict]:
    rows = []
    for n, srt in enumerate(sorts or []):
        field = resolve_field(srt.get("field") or srt.get("Expression") or {}, aliases)
        direction = srt.get("direction") or {1: "Ascending", 2: "Descending"}.get(srt.get("Direction"))
        if field:
            rows.append({"Report ID": report_id, "Page Name": page, "Visual ID": visual_id,
                         "Visual Name": visual_name, "Definition File": definition_file, **field,
                         "Direction": direction, "Ordinal": n})
    return rows


_PAGE_DISPLAY = {0: "FitToPage", 1: "FitToWidth", 2: "ActualSize"}


def _is_hidden(node: dict) -> bool | None:
    for key in ("isHidden", "isHiddenInViewMode", "hidden"):
        value = node.get(key)
        if isinstance(value, bool):
            return value
    visibility = node.get("visibility")
    if isinstance(visibility, bool):
        return visibility
    if visibility in (0, 1):
        return visibility == 1
    if isinstance(visibility, str):
        normalized = visibility.casefold()
        if normalized in ("hidden", "visible"):
            return normalized == "hidden"
    return None


def _setting(prop: dict) -> str | None:
    """A formatting property's plain value: a literal, or a colour (explicit or a theme palette slot)."""
    expr = prop.get("expr") or ((prop.get("solid") or {}).get("color") or {}).get("expr") or {}
    if "Literal" in expr:
        return _literal_text(expr["Literal"].get("Value"))
    if "ThemeDataColor" in expr:
        node = expr["ThemeDataColor"]
        return f"theme:{node.get('ColorId')}" + (f"/{node['Percent']}" if node.get("Percent") else "")
    return None


def _stop(node: dict | None) -> tuple[str | None, str | None]:
    """One gradient stop -> (colour, threshold value)."""
    node = node or {}
    color = _setting({"expr": node.get("color") or {}}) if node.get("color") else None
    value = node.get("value", {}).get("Literal", {}).get("Value")
    return color, _literal_text(value) if value is not None else None


def _conditional(prop: dict, aliases: dict) -> dict | None:
    """
    A property driven by data rather than a literal: a colour scale (FillRule),
    if/else colour rules (Conditional) or a colour taken from a measure's value.
    """
    expr = prop.get("expr") or ((prop.get("solid") or {}).get("color") or {}).get("expr") or {}
    if "FillRule" in expr:
        rule = expr["FillRule"]
        gradient = rule.get("linearGradient2") or rule.get("linearGradient3") or {}
        field = resolve_field(rule.get("Input", {}), aliases) or {}
        (min_c, min_v), (mid_c, mid_v), (max_c, max_v) = (_stop(gradient.get(k)) for k in ("min", "mid", "max"))
        return {"Rule Type": "Gradient", "Field": field, "Min Color": min_c, "Min Value": min_v, "Mid Color": mid_c,
                "Mid Value": mid_v, "Max Color": max_c, "Max Value": max_v, "Rules": None}
    if "Conditional" in expr:
        cases = [{"Condition": condition_text(c.get("Condition", {}), aliases),
                  "Value": _literal_text(c.get("Value", {}).get("Literal", {}).get("Value"))}
                 for c in expr["Conditional"].get("Cases", [])]
        return {"Rule Type": "Rules", "Field": {}, "Min Color": None, "Min Value": None, "Mid Color": None,
                "Mid Value": None, "Max Color": None, "Max Value": None, "Rules": cases}
    field = resolve_field(expr, aliases) if expr and "Literal" not in expr else None
    if field:  # the property takes the value of a measure/column
        return {"Rule Type": "Field value", "Field": field, "Min Color": None, "Min Value": None, "Mid Color": None,
                "Mid Value": None, "Max Color": None, "Max Value": None, "Rules": None}
    return None


def _selector_text(selector: dict | None) -> str:
    """What a formatting entry applies to: one field's queryRef, a data point, a named state, or the whole visual."""
    selector = selector or {}
    return selector.get("metadata") or selector.get("id") or ("data point" if selector.get("data") else "")


def _paragraph_text(paragraphs: list) -> str:
    """A text box's content: its paragraphs' text runs (the only formatting property that is a list, not a node)."""
    return "\n".join("".join(run["value"] for run in p.get("textRuns") or [] if isinstance(run, dict) and isinstance(run.get("value"), str))
                     for p in paragraphs if isinstance(p, dict))


def _paragraph_style(paragraphs: list) -> str | None:
    """The look of a text box's first non-empty run as JSON ({color, size, bold, align}), or None when it sets none."""
    for p in paragraphs:
        for run in (p.get("textRuns") or []) if isinstance(p, dict) else []:
            if not (isinstance(run, dict) and isinstance(run.get("value"), str) and run["value"].strip()):
                continue
            style = run.get("textStyle") if isinstance(run.get("textStyle"), dict) else {}
            size = re.match(r"[\d.]+", str(style.get("fontSize") or ""))
            look = {"color": style.get("color"), "size": float(size.group(0)) if size else None,
                    "bold": style.get("fontWeight") == "bold" or None, "align": p.get("horizontalTextAlignment")}
            look = {k: v for k, v in look.items() if v is not None}
            return json.dumps(look) if look else None
    return None


def _format_rows(objects: dict | None, scope: str, report_id: str, page: str | None, visual: str | None,
                 aliases: dict | None = None, visual_name: str | None = None,
                 definition_file: str | None = None) -> tuple[list[dict], list[dict]]:
    """
    (formatting rows, conditional-format rows) from a visual's / container's / page's `objects`
    ({object: [{properties, selector}]}) — the same shape in PBIR and the legacy layout.
    """
    plain, conditional = [], []
    where = {
        "Report ID": report_id, "Page Name": page, "Visual ID": visual, "Visual Name": visual_name,
        "Definition File": definition_file,
    }
    for obj, items in (objects or {}).items():
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            selector = _selector_text(item.get("selector"))
            for prop, node in (item.get("properties") or {}).items():
                if isinstance(node, list):  # a text box's `paragraphs`
                    if prop == "paragraphs" and (text := _paragraph_text(node)):
                        plain.append({**where, "Scope": scope, "Object": obj, "Selector": selector, "Property": prop,
                                      "Value": text})
                        if look := _paragraph_style(node):
                            plain.append({**where, "Scope": scope, "Object": obj, "Selector": selector,
                                          "Property": "paragraphStyle", "Value": look})
                    continue
                if not isinstance(node, dict):
                    continue
                rule = _conditional(node, aliases or {})
                if rule:
                    field = rule.pop("Field")
                    conditional.append({**where, "Object": obj, "Selector": selector, "Property": prop, **rule,
                                        "Input Table": field.get("Table Name"), "Input Field": field.get("Field Name"),
                                        "Input Aggregation": field.get("Aggregation")})
                elif (value := _setting(node)) is not None:
                    plain.append({**where, "Scope": scope, "Object": obj, "Selector": selector, "Property": prop,
                                  "Value": value})
    return plain, conditional


def _literal_title(objects: dict) -> str | None:
    for item in (objects or {}).get("title", []):
        text = item.get("properties", {}).get("text", {}).get("expr", {}).get("Literal", {}).get("Value")
        if isinstance(text, str):
            return text.strip("'")
    return None


def _filter_rows(
    filters: list, level: str, report_id: str, page: str | None, visual_id: str | None,
    aliases: dict | None = None, visual_name: str | None = None, definition_file: str | None = None,
) -> list[dict]:
    rows = []
    for f in filters or []:
        field = resolve_field(f.get("field") or f.get("expression") or {}, aliases)
        if field:
            rows.append({
                "Report ID": report_id, "Page Name": page, "Visual ID": visual_id, "Visual Name": visual_name,
                "Definition File": definition_file,
                "Usage Level": level, "Usage Role": "Filter", "Filter Type": f.get("type"),
                "Query Ref": f.get("name"), **field, **_filter_state(f, aliases),
            })
    return rows


def _measure_rows(report_id: str, entities: list, definition_file: str | None = None) -> list[dict]:
    """Report-level measures (created in a thin report on top of a shared dataset)."""
    return [{"Report ID": report_id, "Table Name": e.get("name"), "Measure Name": m.get("name"),
             "Expression": m.get("expression"), "Data Type": m.get("dataType"), "Format String": m.get("formatString"),
             "Definition File": definition_file}
            for e in entities or [] for m in e.get("measures", [])]


def _parse_pbir(report_id: str, files: dict[str, str]) -> dict:
    out = {"visuals": [], "field_usage": [], "report_measures": [], "visual_sorts": [], "visual_formatting": [], "visual_conditional_formats": [], "pages": [], "theme": None}
    report = json.loads(files.get("Report/definition/report.json", "{}"))
    themes = report.get("themeCollection", {})
    out["theme"] = (themes.get("customTheme") or themes.get("baseTheme") or {}).get("name")
    out["field_usage"] += _filter_rows(
        report.get("filterConfig", {}).get("filters"), "Report", report_id, None, None,
        definition_file="Report/definition/report.json",
    )
    ext = files.get("Report/definition/reportExtensions.json")
    if ext:
        out["report_measures"] += _measure_rows(
            report_id, json.loads(ext).get("entities"), "Report/definition/reportExtensions.json",
        )
    for path, text in files.items():
        parts = path.split("/")
        if len(parts) == 5 and parts[4] == "page.json":
            page = json.loads(text)
            page_id = page.get("name") or parts[3]
            out["pages"].append({
                "Report ID": report_id, "Page ID": page_id, "Page Name": page_id,
                "Display Name": page.get("displayName"),
                "Is Hidden": _is_hidden(page), "Width": page.get("width"), "Height": page.get("height"),
                "Display Option": page.get("displayOption"), "Definition File": path,
            })
            plain, rules = _format_rows(
                page.get("objects"), "Page", report_id, page_id, None, definition_file=path,
            )
            out["visual_formatting"] += plain
            out["visual_conditional_formats"] += rules
            out["field_usage"] += _filter_rows(
                page.get("filterConfig", {}).get("filters"), "Page", report_id, page_id, None,
                definition_file=path,
            )
        if len(parts) == 7 and parts[6] == "visual.json":
            page_name, v = parts[3], json.loads(text)
            visual = v.get("visual") or {}
            pos = v.get("position", {})
            title = _literal_title(visual.get("visualContainerObjects"))
            visual_name = v.get("displayName") or title
            out["visuals"].append({
                "Report ID": report_id, "Page ID": page_name, "Page Name": page_name, "Visual ID": v.get("name"),
                "Visual ID Status": (
                    "Available in visual definition" if v.get("name")
                    else "Not present in visual definition"
                ),
                "Visual Name": visual_name,
                "Visual Type": visual.get("visualType") or ("group" if "visualGroup" in v else None),
                "Title": title or (v.get("visualGroup") or {}).get("displayName"),
                "Is Hidden": _is_hidden(v) if _is_hidden(v) is not None else _is_hidden(visual),
                "Definition File": path,
                "Parent Group": v.get("parentGroupName"),
                "X": pos.get("x"), "Y": pos.get("y"), "Width": pos.get("width"), "Height": pos.get("height"),
                "Z Index": pos.get("z"),
                "Z Index Status": (
                    "Available in visual position" if pos.get("z") is not None
                    else "Not provided by PBIR visual definition"
                ),
                "Z Index Metadata Source": path,
            })
            for scope, objects in (("Visual", visual.get("objects")), ("Container", visual.get("visualContainerObjects"))):
                plain, rules = _format_rows(objects, scope, report_id, page_name, v.get("name"),
                                            visual_name=visual_name, definition_file=path)
                out["visual_formatting"] += plain
                out["visual_conditional_formats"] += rules
            for role, state in (visual.get("query", {}).get("queryState") or {}).items():
                for proj in state.get("projections", []):
                    field = resolve_field(proj.get("field"))
                    if field:
                        out["field_usage"].append({
                            "Report ID": report_id, "Page Name": page_name, "Visual ID": v.get("name"),
                            "Visual Name": visual_name,
                            "Definition File": path,
                            "Usage Level": "Visual", "Usage Role": role, "Filter Type": None,
                            "Query Ref": proj.get("queryRef"), **field, **_FILTER_COLS})
            out["visual_sorts"] += _sort_rows(
                visual.get("query", {}).get("sortDefinition", {}).get("sort"), report_id,
                page_name, v.get("name"), visual_name, definition_file=path,
            )
            out["field_usage"] += _filter_rows(
                (v.get("filterConfig", {}).get("filters") or []) + _slicer_filter(visual.get("objects")),
                "Visual", report_id, page_name, v.get("name"), visual_name=visual_name, definition_file=path)
    return out


def _loads(value) -> dict:
    return json.loads(value) if isinstance(value, str) and value else (value or {})


def _parse_legacy(report_id: str, layout: dict) -> dict:
    out = {"visuals": [], "field_usage": [], "report_measures": [], "visual_sorts": [], "visual_formatting": [], "visual_conditional_formats": [], "pages": [], "theme": None}
    config = _loads(layout.get("config"))
    themes = config.get("themeCollection", {})
    out["theme"] = (themes.get("customTheme") or themes.get("baseTheme") or {}).get("name")
    out["field_usage"] += _filter_rows(
        _loads(layout.get("filters")) or [], "Report", report_id, None, None, definition_file="Report/Layout",
    )
    for ext in config.get("modelExtensions", []):
        out["report_measures"] += _measure_rows(report_id, ext.get("entities"), "Report/Layout")
    for section in layout.get("sections", []):
        page_name = section.get("name")
        out["pages"].append({
            "Report ID": report_id, "Page ID": page_name, "Page Name": page_name,
            "Display Name": section.get("displayName"),
            "Is Hidden": _is_hidden(section), "Width": section.get("width"), "Height": section.get("height"),
            "Display Option": _PAGE_DISPLAY.get(section.get("displayOption"), section.get("displayOption")),
            "Definition File": "Report/Layout",
        })
        plain, rules = _format_rows(
            _loads(section.get("config")).get("objects"), "Page", report_id, page_name, None,
            definition_file="Report/Layout",
        )
        out["visual_formatting"] += plain
        out["visual_conditional_formats"] += rules
        out["field_usage"] += _filter_rows(
            _loads(section.get("filters")) or [], "Page", report_id, page_name, None, definition_file="Report/Layout",
        )
        for container in section.get("visualContainers", []):
            cfg = _loads(container.get("config"))
            sv = cfg.get("singleVisual") or {}
            name = cfg.get("name")
            pos = (cfg.get("layouts") or [{}])[0].get("position", {})
            title = _literal_title(sv.get("vcObjects")) or (cfg.get("singleVisualGroup") or {}).get("displayName")
            visual_name = cfg.get("displayName") or title
            out["visuals"].append({
                "Report ID": report_id, "Page ID": page_name, "Page Name": page_name,
                "Visual ID": name, "Visual Name": visual_name,
                "Visual ID Status": (
                    "Available in legacy layout" if name else "Not present in legacy layout"
                ),
                "Visual Type": sv.get("visualType") or ("group" if "singleVisualGroup" in cfg else None),
                "Title": title, "Is Hidden": _is_hidden(cfg) if _is_hidden(cfg) is not None else _is_hidden(sv),
                "Definition File": "Report/Layout",
                "Parent Group": cfg.get("parentGroupName"),
                "X": pos.get("x"), "Y": pos.get("y"), "Width": pos.get("width"), "Height": pos.get("height"),
                "Z Index": pos.get("z"),
                "Z Index Status": (
                    "Available in layout position" if pos.get("z") is not None
                    else "Not provided by legacy layout"
                ),
                "Z Index Metadata Source": "Report/Layout",
            })
            query = sv.get("prototypeQuery") or {}
            aliases = {f.get("Name"): f.get("Entity") for f in query.get("From", [])}
            for scope, objects in (("Visual", sv.get("objects")), ("Container", sv.get("vcObjects"))):
                plain, rules = _format_rows(
                    objects, scope, report_id, page_name, name, aliases, visual_name, "Report/Layout",
                )
                out["visual_formatting"] += plain
                out["visual_conditional_formats"] += rules
            selects = {s.get("Name"): s for s in query.get("Select", [])}
            for role, projections in (sv.get("projections") or {}).items():
                for proj in projections:
                    field = resolve_field(selects.get(proj.get("queryRef"), {}), aliases)
                    if field:
                        out["field_usage"].append({
                            "Report ID": report_id, "Page Name": page_name, "Visual ID": name,
                            "Visual Name": visual_name,
                            "Definition File": "Report/Layout",
                            "Usage Level": "Visual", "Usage Role": role, "Filter Type": None,
                            "Query Ref": proj.get("queryRef"), **field, **_FILTER_COLS})
            out["visual_sorts"] += _sort_rows(
                query.get("OrderBy"), report_id, page_name, name, visual_name, aliases, "Report/Layout",
            )
            out["field_usage"] += _filter_rows(
                (_loads(container.get("filters")) or []) + _slicer_filter(sv.get("objects")),
                "Visual", report_id, page_name, name, aliases, visual_name, "Report/Layout")
    return out


def _decode(raw: bytes) -> str:
    return raw.decode("utf-16-le") if raw[1:2] == b"\x00" else raw.decode("utf-8-sig")


def parse_definition_parts(report_id: str, parts: dict[str, str]) -> dict:
    """
    Same result as parse_pbix, from Fabric's report getDefinition parts ({path: text}):
    PBIR files live under definition/, a legacy report ships its layout as report.json.
    """
    if any(p.startswith("definition/pages/") for p in parts):
        files = {f"Report/{p}": t for p, t in parts.items() if p.startswith("definition/") and p.endswith(".json")}
        return {**_parse_pbir(report_id, files), "format": "PBIR"}
    if "report.json" in parts:
        return {**_parse_legacy(report_id, json.loads(parts["report.json"])), "format": "Legacy Layout"}
    raise ValueError("Report definition has neither PBIR pages nor a legacy report.json.")


def parse_pbix(report_id: str, pbix: bytes) -> dict:
    """{"visuals", "field_usage", "report_measures", "visual_sorts", "visual_formatting", "visual_conditional_formats", "pages", "theme", "format"} for one exported report."""
    with zipfile.ZipFile(io.BytesIO(pbix)) as z:
        names = z.namelist()
        if "Report/Layout" in names:
            parsed = _parse_legacy(report_id, json.loads(_decode(z.read("Report/Layout"))))
            return {**parsed, "format": "Legacy Layout"}
        files = {n: _decode(z.read(n)) for n in names if n.startswith("Report/definition/") and n.endswith(".json")}
    if not files:
        raise ValueError("Exported file has neither Report/Layout nor a PBIR Report/definition.")
    return {**_parse_pbir(report_id, files), "format": "PBIR"}
