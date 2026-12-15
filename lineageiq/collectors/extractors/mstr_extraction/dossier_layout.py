"""
Dashboard layout and visual formatting for one MicroStrategy dossier --
where every card, filter, image, text box and shape sits on its canvas, how
big it is, and how its visualization is styled (map style, chart shape,
fonts, colors) -- everything a faithful rebuild in another tool needs and
that /api/v2/dossiers/{id}/definition and the per-visualization endpoint
never return (checked live: their responses carry no geometry, no fonts, no
colors, and nothing in this environment's openapi.json adds any).

The one place the REST API does expose it is the package export,
POST /api/documents/{id}/instances/{instanceId}/mstr (works for a dossier's
own instance, from a fresh one): a base64 zip whose `<dossierId>.delta` entry is the whole
dossier definition in MicroStrategy's proprietary binary object
serialization. That container is NOT parsed here -- only the parts of it
that are plain text inside it:

  * Every string in the stream is length-prefixed the same way:
        01 08 <len:int64> 08 <-(len+1):int64> <len bytes, NUL-terminated>
    (the second int64 is a check value, which also makes a false match
    practically impossible). _tagged_strings() reads exactly that.
  * The page layout is stored as JSON text among those strings, in two
    shapes (confirmed on 12 dossiers, flow and free-form):
      - flow layout: {"t":"b","o":"v","children":[{"t":"b","o":"h",
        "children":[{"t":"c","k":"W62","w":237,"h":147,"l":25}, ...]}]}
        -- rows/columns of boxes ("b") holding cells ("c"), pixel sizes,
        "l" = percent share of the parent along its axis;
      - free-form layout: {"floatChildren":{"t":"g","width":"100|1168px",
        "height":"100|964px","children":[{"t":"flc","k":"W198",
        "left":"1.52|17.78px","top":..., "width":..., "height":...,
        "zIndex":"2"}, {"t":"g","n":"KPIs","children":[...]}]}}
        -- every value is "percent of parent|pixels", groups nest.
    Both are resolved here into absolute pixel boxes within the canvas,
    plus the same box as a percentage of the canvas so a consumer can scale
    it to any target size.
  * Each visualization's style lives in a "<props><widgetProps><fmt>" XML
    string that follows its viewer class name
    ("com.microstrategy...KPICardApplicationViewer"). A map's also says
    how it is drawn (marker / bubble / area / density) -- see map_layer().
  * Images, shapes and text boxes keep their URL / SVG / text just before
    their key.

What is NOT read, on purpose: the binary fields around those strings (a
number of per-node doubles exist but their meaning varies by node type, and
the layout JSON already carries the same information in a self-describing
form), and anything about text-box typography (no font record for text
boxes was found in any of the 12 dossiers examined).

The style records do not name the visualization they belong to (a dossier
with four KPIs and three KPI records exists, since a visualization left at
its defaults has none), so a record is attached to a visualization only
when exactly one visualization and exactly one record share a family
(match_basis = "unique_family") or every candidate record is identical
(match_basis = "identical_family"); otherwise it is kept unattached, in
order, at the dossier level -- never guessed onto the wrong card.
"""
import base64
import io
import json
import logging
import re
import struct
import zipfile
from html import unescape
from xml.etree import ElementTree

import requests
from mstrio.connection import Connection

from .common import _post_instance

_logger = logging.getLogger(__name__)

# The export builds the whole package server-side before the first byte
# comes back (2 MB+ for a mid-sized dashboard), so it gets its own read
# timeout rather than the 120s default.
_EXPORT_TIMEOUT = (10, 300)

_STRING_RE = re.compile(rb"\x01\x08(.{8})\x08(.{8})", re.DOTALL)
_MAX_STRING_BYTES = 8_000_000


class LayoutExtractionError(Exception):
    """The package could not be exported or understood -- the dossier's other metadata is unaffected."""


# =============================================================================
# Package export + string stream
# =============================================================================

def fetch_dossier_delta(conn: Connection, dossier_id: str) -> bytes:
    """
    The dossier's `.delta` definition bytes, from the .mstr package export.

    Exports from a FRESH instance of its own, not the one the visualizations
    were just executed on: that one answers the export with HTTP 404 once it
    has been busy for a while (confirmed live -- "Premium Dasboard", ~48s of
    visualization/filter fetching, 404 on every run; the same dossier
    exported from a new instance succeeds).
    """
    base = conn.base_url.rstrip("/")
    try:
        created = _post_instance(conn._session, f"{base}/api/dossiers/{dossier_id}/instances")
        if created.status_code != 201:
            raise LayoutExtractionError(f"export instance creation failed: HTTP {created.status_code}")
        instance_id = created.json().get("mid")
        resp = conn._session.post(
            f"{base}/api/documents/{dossier_id}/instances/{instance_id}/mstr", timeout=_EXPORT_TIMEOUT
        )
    except requests.exceptions.RequestException as exc:
        raise LayoutExtractionError(f"package export failed: {exc}") from exc
    try:
        if resp.status_code != 200:
            raise LayoutExtractionError(f"package export failed: HTTP {resp.status_code}")
        try:
            archive = zipfile.ZipFile(io.BytesIO(base64.b64decode(resp.json()["data"])))
        except (ValueError, KeyError, zipfile.BadZipFile) as exc:
            raise LayoutExtractionError(f"package export was not a readable archive: {exc}") from exc
    finally:
        try:
            conn._session.delete(f"{base}/api/dossiers/{dossier_id}/instances/{instance_id}", timeout=_EXPORT_TIMEOUT)
        except requests.exceptions.RequestException:
            pass  # best effort -- the server expires idle instances on its own
    deltas = [n for n in archive.namelist() if n.lower().endswith(".delta")]
    preferred = [n for n in deltas if n.rsplit("/", 1)[-1].upper() == f"{dossier_id.upper()}.DELTA"]
    if not (preferred or deltas):
        raise LayoutExtractionError("package export held no dossier definition (.delta) entry")
    return archive.read((preferred or deltas)[0])


def _tagged_strings(raw: bytes) -> list[tuple[int, str]]:
    """[(offset, text)] for every length-prefixed string in the stream, in file order."""
    out: list[tuple[int, str]] = []
    for m in _STRING_RE.finditer(raw):
        length = struct.unpack("<q", m.group(1))[0]
        check = struct.unpack("<q", m.group(2))[0]
        if 0 < length <= _MAX_STRING_BYTES and check == -(length + 1):
            text = raw[m.end():m.end() + length].rstrip(b"\x00").decode("utf-8", errors="replace")
            out.append((m.start(), text))
    return out


# =============================================================================
# Definition -> the items a canvas can hold
# =============================================================================

def _definition_items(definition: dict) -> dict[str, dict]:
    """
    {key: item} for everything placed on a page: visualizations, selectors,
    fields (image/text/shape/...), panel stacks and the panels in them
    (recursively -- a panel holds its own visualizations).
    """
    items: dict[str, dict] = {}

    def add(key, item_type, subtype, name, ctx, panel_key=None, panel_stack_key=None):
        if key and key not in items:
            items[key] = {
                "key": key, "item_type": item_type, "item_subtype": subtype, "name": name,
                "chapter_key": ctx[0], "page_key": ctx[1], "panel_key": panel_key,
                "panel_stack_key": panel_stack_key,
            }

    def walk_page(container: dict, ctx, panel_key=None, panel_stack_key=None):
        for v in container.get("visualizations") or []:
            add(v.get("key"), "visualization", v.get("visualizationType"), v.get("name"), ctx, panel_key, panel_stack_key)
        for f in container.get("fields") or []:
            add(f.get("key"), "field", f.get("fieldType"), f.get("name"), ctx, panel_key, panel_stack_key)
        for s in container.get("selectors") or []:
            add(s.get("key"), "selector", s.get("displayStyle"), s.get("name"), ctx, panel_key, panel_stack_key)
        for stack in container.get("panelStacks") or []:
            add(stack.get("key"), "panel_stack", None, stack.get("name"), ctx, panel_key, panel_stack_key)
            for panel in stack.get("panels") or []:
                add(panel.get("key"), "panel", None, panel.get("name"), ctx, panel_key, stack.get("key"))
                walk_page(panel, ctx, panel.get("key"), stack.get("key"))

    for chapter in definition.get("chapters") or []:
        for page in chapter.get("pages") or []:
            walk_page(page, (chapter.get("key"), page.get("key")))
    return items


# =============================================================================
# Layout JSON -> absolute boxes
# =============================================================================

def _pct_px(value) -> tuple[float | None, float | None]:
    """'1.52|17.78px' -> (1.52, 17.78); a bare number -> (None, number)."""
    if value is None:
        return None, None
    text = str(value)
    pct_text, _, px_text = text.partition("|")
    try:
        if not px_text:
            return None, float(pct_text.replace("px", ""))
        return float(pct_text), float(px_text.replace("px", ""))
    except ValueError:
        return None, None


def _node_size(node: dict) -> tuple[float, float]:
    """A flow node's (w, h): its own when recorded, else the sum/max of its children's along its axis."""
    w, h = node.get("w"), node.get("h")
    if isinstance(w, (int, float)) and isinstance(h, (int, float)):
        return float(w), float(h)
    sizes = [_node_size(c) for c in node.get("children") or []]
    if not sizes:
        return float(w or 0), float(h or 0)
    if node.get("o") == "h":
        return float(w) if isinstance(w, (int, float)) else sum(s[0] for s in sizes), \
            float(h) if isinstance(h, (int, float)) else max(s[1] for s in sizes)
    return float(w) if isinstance(w, (int, float)) else max(s[0] for s in sizes), \
        float(h) if isinstance(h, (int, float)) else sum(s[1] for s in sizes)


def _flow_boxes(root: dict) -> tuple[list[dict], float, float]:
    """
    Every cell of a flow layout as an absolute pixel box, plus the canvas
    (w, h). A vertical box stacks its children top to bottom, a horizontal
    one left to right; `flow_row` is the child's index within its nearest
    vertical ancestor and `flow_col` within its nearest horizontal one.
    """
    boxes: list[dict] = []
    canvas_w, canvas_h = _node_size(root)

    def place(node, x, y, row, col, parent_orientation, order):
        w, h = _node_size(node)
        if node.get("t") == "c":
            boxes.append({
                "key": node.get("k"), "x_px": x, "y_px": y, "w_px": w, "h_px": h,
                "layout_weight": node.get("l"), "flow_row": row, "flow_col": col,
                "parent_orientation": parent_orientation, "z_index": None, "hidden_code": None,
                "order": len(boxes),
            })
            return
        orientation = node.get("o") or "v"
        cursor = 0.0
        for index, child in enumerate(node.get("children") or []):
            cw, ch = _node_size(child)
            if orientation == "h":
                place(child, x + cursor, y, row, index, orientation, order)
                cursor += cw
            else:
                place(child, x, y + cursor, index, col, orientation, order)
                cursor += ch

    place(root, 0.0, 0.0, 0, 0, root.get("o"), 0)
    return boxes, canvas_w, canvas_h


def _float_boxes(root) -> tuple[list[dict], list[dict], float | None, float | None]:
    """
    (cells, groups, canvas_w, canvas_h) of a free-form layout. Children sit
    inside their group, so a child's absolute box is its group's origin plus
    its own left/top. A group is reported too (its name is what the author
    called "KPIs" / "Logo"), with `parent_key` on everything inside it.
    """
    if not isinstance(root, dict):
        return [], [], None, None
    _, canvas_w = _pct_px(root.get("width"))
    _, canvas_h = _pct_px(root.get("height"))
    cells: list[dict] = []
    groups: list[dict] = []

    def walk(group: dict, origin_x: float, origin_y: float, parent_key, group_w, group_h):
        for child in group.get("children") or []:
            left_pct, left = _pct_px(child.get("left"))
            top_pct, top = _pct_px(child.get("top"))
            width_pct, width = _pct_px(child.get("width"))
            height_pct, height = _pct_px(child.get("height"))
            x = origin_x + (left or 0.0)
            y = origin_y + (top or 0.0)
            box = {
                "key": child.get("k"), "x_px": x, "y_px": y, "w_px": width, "h_px": height,
                "parent_key": parent_key, "z_index": _as_int(child.get("zIndex")),
                "hidden_code": _as_int(child.get("hidden")), "layout_weight": child.get("l"),
                "rel_left_pct": left_pct, "rel_top_pct": top_pct,
                "rel_width_pct": width_pct, "rel_height_pct": height_pct,
                "order": len(cells) + len(groups),
            }
            if child.get("t") == "g":
                box["name"] = child.get("n")
                groups.append(box)
                walk(child, x, y, child.get("k"), width, height)
            else:
                cells.append(box)

    walk(root, 0.0, 0.0, None, canvas_w, canvas_h)
    return cells, groups, canvas_w, canvas_h


def _as_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _layout_blocks(strings: list[tuple[int, str]]) -> list[dict]:
    blocks = []
    for offset, text in strings:
        if not text.startswith("{") or ("children" not in text and "floatChildren" not in text):
            continue
        try:
            block = json.loads(text)
        except ValueError:
            continue
        if isinstance(block, dict) and block.get("t") in ("b", "c"):
            block["_offset"] = offset
            blocks.append(block)
    return blocks


def _leaf_keys(node, out: set[str]) -> None:
    if isinstance(node, dict):
        key = node.get("k")
        if isinstance(key, str) and node.get("t") in ("c", "flc"):
            out.add(key)
        for value in node.values():
            _leaf_keys(value, out)
    elif isinstance(node, list):
        for value in node:
            _leaf_keys(value, out)


def _is_shell(block: dict) -> bool:
    """The Library UI's own frame (properties pane + 'layout' area) -- not dashboard content."""
    keys: set[str] = set()
    _leaf_keys(block, keys)
    return "layout" in keys or not keys


def _build_canvases(blocks: list[dict], items: dict[str, dict]) -> tuple[list[dict], dict[str, dict]]:
    """
    ([canvas, ...], {item_key: geometry}). A block is attributed to the page
    (or panel -- a free-form block carries its panel's key as `rk`) that
    owns the items it positions; each (canvas_key, layout_kind) is one row.
    """
    canvases: list[dict] = []
    geometry: dict[str, dict] = {}

    for block in blocks:
        if _is_shell(block):
            continue
        keys: set[str] = set()
        _leaf_keys(block, keys)
        known = [k for k in keys if k in items]
        if not known:
            continue
        panel_key = None
        rk = block.get("rk") or _first_rk(block.get("floatChildren"))
        if rk and rk in items:
            panel_key = rk
        owner = items[panel_key] if panel_key else items[sorted(known)[0]]
        canvas_key = panel_key or owner["page_key"]

        if block.get("children"):
            boxes, canvas_w, canvas_h = _flow_boxes(block)
            _record(canvases, geometry, "flow", canvas_key, owner, panel_key, canvas_w, canvas_h, boxes, [], block, items)
        float_root = block.get("floatChildren")
        if isinstance(float_root, dict) and float_root.get("children"):
            cells, groups, canvas_w, canvas_h = _float_boxes(float_root)
            _record(canvases, geometry, "float", canvas_key, owner, panel_key, canvas_w, canvas_h, cells, groups, block, items)
    return canvases, geometry


def _first_rk(float_root) -> str | None:
    if isinstance(float_root, dict):
        for child in float_root.get("children") or []:
            if isinstance(child, dict) and child.get("rk"):
                return child["rk"]
            nested = _first_rk(child)
            if nested:
                return nested
    return None


def _record(canvases, geometry, kind, canvas_key, owner, panel_key, canvas_w, canvas_h, cells, groups, block, items):
    size = block.get("canvasSize") or {}
    canvases.append({
        "canvas_key": canvas_key, "layout_kind": kind,
        "canvas_kind": "panel" if panel_key else "page",
        "chapter_key": owner["chapter_key"], "page_key": owner["page_key"], "panel_key": panel_key,
        "width_px": canvas_w, "height_px": canvas_h,
        "size_type": _as_int(size.get("sizeType")),
        "size_setting": size.get("sizeSetting") if isinstance(size.get("sizeSetting"), dict) else None,
        "layout_raw": {k: v for k, v in block.items() if k != "_offset"},
    })
    for box in cells + groups:
        key = box.get("key")
        if not key:
            continue
        is_group = box in groups
        if not is_group and key not in items:
            continue
        w, h = canvas_w or 0, canvas_h or 0
        box = {**box, **{f: _round(box.get(f)) for f in ("x_px", "y_px", "w_px", "h_px")}}
        geometry[key] = {
            **box, "layout_kind": kind, "canvas_key": canvas_key, "is_group": is_group,
            "x_pct": _pct(box["x_px"], w), "y_pct": _pct(box["y_px"], h),
            "w_pct": _pct(box["w_px"], w), "h_pct": _pct(box["h_px"], h),
        }


def _round(value) -> float | None:
    """3 decimals, and never -0.0 (a child sitting a rounding error left of its group)."""
    return None if value is None else round(value, 3) + 0.0


def _pct(value, total) -> float | None:
    if value is None or not total:
        return None
    return round(value / total * 100.0, 4) + 0.0


# =============================================================================
# Per-item content (image URL, shape paint, text)
# =============================================================================

_SVG_STYLE_RE = re.compile(r'style="([^"]*)"')
_RGB_RE = re.compile(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)")


def _css_color(text: str | None) -> str | None:
    if not text:
        return None
    m = _RGB_RE.search(text)
    if m:
        return "#{:02x}{:02x}{:02x}".format(*(min(255, int(g)) for g in m.groups()))
    return text.strip() or None


def _css_property(style: str, name: str) -> str | None:
    m = re.search(rf"(?:^|;)\s*{re.escape(name)}\s*:\s*([^;]+)", style)
    return m.group(1).strip() if m else None


def _item_properties(item: dict, strings: list[tuple[int, str]]) -> dict | None:
    """
    What the package stores for non-visualization content: a text box's
    text, an image's URL, a shape's paint. Located by the item's own key
    record -- the first occurrence of the key that is directly preceded by
    its display name (an earlier occurrence is a reference to it, e.g. a
    selector's target list).
    """
    if item["item_type"] != "field":
        return None
    kind = (item.get("item_subtype") or "").lower()
    name = item.get("name") or ""
    key = item["key"]
    index = next(
        (i for i, (_, s) in enumerate(strings) if s == key and i > 0 and strings[i - 1][1] in (name, "Line", "Rectangle", "Oval")),
        None,
    )
    if kind == "text":
        return {"text": name}
    if index is None:
        return None
    if kind == "image":
        for back in (2, 3, 1):
            candidate = strings[index - back][1] if index - back >= 0 else ""
            if candidate.startswith(("http://", "https://", "data:image", "/")):
                return {"image_url": candidate}
        return {}
    if kind == "shape":
        props: dict = {"shape": strings[index - 1][1] if strings[index - 1][1] in ("Line", "Rectangle", "Oval") else None}
        raw = strings[index - 2][1] if index >= 2 else ""
        if raw.startswith("{"):
            try:
                shape = json.loads(raw)
            except ValueError:
                shape = {}
            style = shape.get("s") if isinstance(shape.get("s"), dict) else {}
            if style.get("radius") is not None:
                props["corner_radius"] = style["radius"]
            if "direction" in style:
                props["direction"] = style["direction"]
            svg = shape.get("e") if isinstance(shape.get("e"), str) else ""
            for css in _SVG_STYLE_RE.findall(svg):
                fill = _css_property(css, "fill")
                stroke = _css_property(css, "stroke")
                if fill and "fill" not in props:
                    props["fill"] = _css_color(fill)
                    opacity = _css_property(css, "fill-opacity")
                    if opacity is not None:
                        props["fill_opacity"] = _to_number(opacity)
                if stroke and "stroke" not in props:
                    props["stroke"] = _css_color(stroke)
                    width = _css_property(css, "stroke-width")
                    if width is not None:
                        props["stroke_width"] = _to_number(width)
        return props
    return None


def _to_number(text: str):
    try:
        value = float(text)
    except ValueError:
        return text
    return int(value) if value == int(value) else value


_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_END = b"IEND\xaeB`\x82"


def _embedded_pngs(delta: bytes) -> list[bytes]:
    """Every complete PNG file embedded in the package, in file order (an uploaded dashboard image is stored whole)."""
    out, pos = [], 0
    while (start := delta.find(_PNG_SIGNATURE, pos)) != -1:
        end = delta.find(_PNG_END, start)
        if end == -1:
            break
        out.append(delta[start:end + len(_PNG_END)])
        pos = end + len(_PNG_END)
    return out


def _attach_embedded_images(out_items: list[dict], delta: bytes) -> None:
    """
    An image placed from an upload (rather than a URL) has its file embedded
    in the package, but nothing names which file belongs to which image
    item: each file carries only its own name and SHA-1, and neither appears
    anywhere else in the package or the REST definition (checked on
    "Policy Detail Dashboard v1"). They are matched in order -- the images'
    reading order on the page (top to bottom, left to right) against the
    files' order in the package -- and ONLY when the counts agree exactly;
    any other count means the package holds files that aren't dashboard
    images, so none are attached. Definition order ("Image 1", "Image 2")
    was used before and swapped v1's logos: its package holds the left-hand
    SourceIQ logo first, but defines the right-hand image first.
    """
    uploaded = [it for it in out_items if it["item_type"] == "field" and (it.get("item_subtype") or "").lower() == "image"
                and not (it.get("properties") or {}).get("image_url")]
    files = _embedded_pngs(delta)
    if not uploaded or len(uploaded) != len(files):
        return
    if all(it.get("y_px") is not None and it.get("x_px") is not None for it in uploaded):
        # sorted() is stable: items without a distinct position keep their definition order.
        uploaded = sorted(uploaded, key=lambda it: (it.get("canvas_key") or "", it["y_px"], it["x_px"]))
    for item, data in zip(uploaded, files):
        item["image_data"] = data
        item["properties"] = {**(item.get("properties") or {}), "image_embedded": True,
                              "image_content_type": "image/png", "image_bytes": len(data)}


# =============================================================================
# Visualization style records
# =============================================================================

_VIEWER_PREFIX = "com.microstrategy"
_STYLE_NAME_RE = re.compile(r"^[A-Za-z0-9]+$")
_DEVICE_STYLE_RE = re.compile(r"^(IPhone|IPad)")
# What a record's own style name ends with -- ("Tahoma", "Open Sans" and other font strings sit nearby too).
_STYLE_SUFFIXES = ("Style", "Chart", "KPI", "Map")


def _parse_props(xml_text: str) -> dict:
    """<props><widgetProps><fmt><k value="v"/>... -> {k: v}, structured values (JSON) decoded."""
    out: dict = {}
    try:
        root = ElementTree.fromstring(xml_text)
        elements = [(el.tag, el.attrib.get("value")) for el in root.iter() if "value" in el.attrib]
    except ElementTree.ParseError:
        elements = [(m.group(1), unescape(m.group(2))) for m in re.finditer(r'<(\w+) value="([^"]*)"', xml_text)]
    for tag, value in elements:
        if value is None:
            continue
        out[tag] = _decode_value(value)
    return out


def _decode_value(value: str):
    stripped = value.strip()
    if stripped[:1] in ("{", "["):
        for candidate in (stripped, stripped.replace("'", '"')):
            try:
                return json.loads(candidate)
            except ValueError:
                continue
    return value


def _style_records(strings: list[tuple[int, str]]) -> list[dict]:
    records = []
    for i, (_, text) in enumerate(strings):
        if not text.startswith(_VIEWER_PREFIX) or i + 1 >= len(strings):
            continue
        props_text = strings[i + 1][1]
        if not props_text.lstrip().startswith("<props>"):
            continue
        style = ""
        for back in range(1, 9):
            if i - back < 0:
                break
            candidate = strings[i - back][1]
            if candidate and not _DEVICE_STYLE_RE.match(candidate) and _STYLE_NAME_RE.match(candidate) \
                    and candidate.endswith(_STYLE_SUFFIXES):
                style = candidate
                break
        records.append({
            "ordinal": len(records), "style_name": style, "viewer_class": text.rsplit(".", 1)[-1],
            "props": _parse_props(props_text),
        })
    return records


def _record_family(record: dict) -> str | None:
    style = record["style_name"].lower()
    shape = str(record["props"].get("Shape") or "").lower()
    if "kpicard" in style:
        return "kpi"
    if "comparisonkpi" in style:
        return "comparison_kpi"
    if "heatmap" in style:
        return "heat_map"
    if "map" in style:
        return "map"
    if "donut" in style:
        return "donut"
    if "graphmatrix" in style:
        return {"bar": "bar", "line": "line", "ring": "ring", "circle": "bubble", "area": "area", "pie": "pie"}.get(shape)
    return None


def viz_family(viz_type: str | None) -> str | None:
    t = (viz_type or "").lower()
    if t == "kpi":
        return "kpi"
    if t == "comparison_kpi":
        return "comparison_kpi"
    if "map" in t and "heat" not in t:
        return "map"
    if "heat" in t:
        return "heat_map"
    if "donut" in t:
        return "donut"
    if "histogram" in t or "bar" in t:
        return "bar"
    if "line" in t:
        return "line"
    if "ring" in t:
        return "ring"
    if "bubble" in t or "scatter" in t:
        return "bubble"
    if "area" in t:
        return "area"
    if "pie" in t:
        return "pie"
    return None


def _int_color(value) -> str | None:
    """MicroStrategy stores colors as 0xBBGGRR integers."""
    try:
        n = int(str(value))
    except ValueError:
        return None
    if not 0 <= n <= 0xFFFFFF:
        return None
    return "#{:02x}{:02x}{:02x}".format(n & 0xFF, (n >> 8) & 0xFF, (n >> 16) & 0xFF)


def _font_size(value) -> str | None:
    """A recorded font size as text ("15px", "9pt", "35.39"); blank / absent -> None."""
    if value in (None, ""):
        return None
    if isinstance(value, float):
        return f"{round(value, 2):g}"
    return str(value)


def _usable_color(value) -> str | None:
    return value if isinstance(value, str) and value.startswith("#") else None


def _promote(props: dict) -> dict:
    """
    The handful of style facts a rebuild needs, as plain columns (the full
    props stay alongside). Native visualizations keep these as flat
    `<key value=.../>` entries (KPI cards in a JSON `nfts`); custom ones
    (donut, comparison KPI, ...) keep one JSON object under
    `unifiedProperty` / `properties` with `labelFontOptions`-style blocks.
    """
    nfts = props.get("nfts") if isinstance(props.get("nfts"), dict) else {}
    custom = next((props[k] for k in ("unifiedProperty", "properties") if isinstance(props.get(k), dict)), {})
    label = nfts.get("label") or custom.get("labelFontOptions") or {}
    value = nfts.get("primary_value") or custom.get("valueFontOptions") or custom.get("primaryValueFontOptions") or {}
    flat_family = next((v for k, v in props.items() if k.endswith("FntFml") and isinstance(v, str)), None)
    font_family = flat_family or custom.get("fontFamily") or label.get("family") or label.get("fontFamily")
    background = _int_color(props.get("bgFillClr"))
    bg = props.get("bg")
    if background is None and isinstance(bg, dict):
        background = bg.get("value")
    legend = props.get("showLegend", custom.get("showLegend"))
    bold = label.get("fw")
    if bold is None and isinstance(label.get("fontStyle"), list) and label["fontStyle"]:
        bold = label["fontStyle"][0]
    return {
        "chart_shape": props.get("Shape") or None, "chart_subtype": props.get("Subtype") or None,
        "map_style": props.get("dv") or None, "font_family": font_family if font_family != "?" else None,
        "label_font_size": _font_size(label.get("fsz", label.get("fontSize"))),
        "label_font_color": _usable_color(label.get("fc") or label.get("fontColor")),
        "label_font_bold": bold if isinstance(bold, bool) else None,
        "value_font_size": _font_size(value.get("fsz", value.get("fontSize"))),
        "value_font_color": _usable_color(value.get("fc") or value.get("fontColor")),
        "data_label_font_size": props.get("dlFntSz"), "data_label_font_color": _int_color(props.get("dlFntClr")),
        "background_color": background,
        "show_legend": (legend == "true" if isinstance(legend, str) else legend if isinstance(legend, bool) else None),
        "legend_position": props.get("LegendPosition"),
    }


# mstrmojo.gmaps.EnumGraphicType / EnumMarkerType, from MicroStrategy's own map code (mojo-dossier.js).
_MAP_GRAPHIC_TYPES = {"1": "marker", "2": "bubble", "3": "area", "4": "density", "5": "path"}
_MAP_MARKER_TYPES = {"1": "pin", "2": "square", "3": "diamond", "4": "image", "5": "circle"}
# Map drop zones; each holds "@<n>pLd" (a reference to the bound object) or "" when empty.
_MAP_ZONES = {"ga": "geo_attribute", "lat": "latitude", "lng": "longitude", "gmt": "geometry",
              "cmt": "color_by", "smt": "size_by"}


def map_layer(props: dict | None) -> dict | None:
    """A map style record's layer: graphic type, marker type and bound drop zones; None for a non-map record."""
    if not isinstance(props, dict) or not any(k in props for k in ("gtp", "ga", "lat")):
        return None
    return {
        # No gtp = MicroStrategy's default layer, a marker map.
        "graphic_type": _MAP_GRAPHIC_TYPES.get(str(props.get("gtp") or "1"), "marker"),
        "marker_type": _MAP_MARKER_TYPES.get(str(props.get("mtp") or "")),
        "bound": sorted(name for key, name in _MAP_ZONES.items() if props.get(key)),
    }


def _attach_records(records: list[dict], viz_by_key: dict[str, dict]) -> None:
    """Sets record["visualization_key"]/["match_basis"] per the module docstring's rule; others stay None."""
    for record in records:
        record["family"] = _record_family(record)
        record["visualization_key"] = None
        record["match_basis"] = None
    viz_by_family: dict[str, list[str]] = {}
    for key, item in viz_by_key.items():
        family = viz_family(item.get("item_subtype"))
        if family:
            viz_by_family.setdefault(family, []).append(key)
    for family, viz_keys in viz_by_family.items():
        candidates = [r for r in records if r["family"] == family]
        if not candidates:
            continue
        identical = all(c["props"] == candidates[0]["props"] for c in candidates)
        if len(viz_keys) == 1 and len(candidates) == 1:
            candidates[0]["visualization_key"], candidates[0]["match_basis"] = viz_keys[0], "unique_family"
        elif identical and (len(viz_keys) == 1 or len(viz_keys) == len(candidates)):
            # Interchangeable records: which one lands on which visualization cannot matter.
            for viz_key, record in zip(viz_keys, candidates):
                record["visualization_key"], record["match_basis"] = viz_key, "identical_family"


# =============================================================================
# Entry point
# =============================================================================

def build_dossier_layout(definition: dict, delta: bytes) -> dict:
    """
    {"canvases": [...], "items": [...], "format_records": [...]} for one
    dossier -- see the module docstring for what each holds and what is
    deliberately left out. `items` has a row for EVERY placed object in the
    definition (geometry fields are None for one the package gives no box,
    e.g. a dossier left on automatic layout).
    """
    items = _definition_items(definition)
    strings = _tagged_strings(delta)
    canvases, geometry = _build_canvases(_layout_blocks(strings), items)

    out_items: list[dict] = []
    for key, item in items.items():
        box = geometry.get(key)
        out_items.append({
            **item, "is_group": False, "parent_key": None, "layout_kind": "auto", "canvas_key": None,
            "x_px": None, "y_px": None, "w_px": None, "h_px": None,
            "x_pct": None, "y_pct": None, "w_pct": None, "h_pct": None,
            "z_index": None, "hidden_code": None, "layout_weight": None,
            "flow_row": None, "flow_col": None, "order": None,
            "properties": _item_properties(item, strings),
            **{k: v for k, v in (box or {}).items() if k not in ("key", "name")},
        })
    for key, box in geometry.items():
        if box.get("is_group"):
            out_items.append({
                "key": key, "item_type": "group", "item_subtype": None, "name": box.get("name"),
                "chapter_key": None, "page_key": None, "panel_key": None, "panel_stack_key": None,
                "properties": None, **{k: v for k, v in box.items() if k not in ("key", "name")},
            })
    canvas_page = {c["canvas_key"]: (c["chapter_key"], c["page_key"], c["panel_key"]) for c in canvases}
    for item in out_items:
        if item["item_type"] == "group" and item.get("canvas_key") in canvas_page:
            item["chapter_key"], item["page_key"], item["panel_key"] = canvas_page[item["canvas_key"]]

    _attach_embedded_images(out_items, delta)
    records = _style_records(strings)
    _attach_records(records, {k: v for k, v in items.items() if v["item_type"] == "visualization"})
    for record in records:
        record.update(_promote(record["props"]))

    return {"canvases": canvases, "items": out_items, "format_records": records}
