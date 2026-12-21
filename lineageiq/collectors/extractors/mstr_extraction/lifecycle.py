from typing import Any, Callable
import logging

from mstrio.connection import Connection

from .common import _get
from .constants import CUBE_SUBTYPES, NA_NOT_EXPOSED, _REQUEST_TIMEOUT


_logger = logging.getLogger(__name__)


def _fetch_cache_entries(conn: Connection, obj_id: str, kind: str) -> tuple[list[dict] | None, str | None]:
    base = conn.base_url.rstrip("/")
    path = "document" if kind == "dossier" else "report"
    r = conn._session.get(f"{base}/api/monitors/caches/{path}/{obj_id}", params={"projectId": conn.project_id}, timeout=_REQUEST_TIMEOUT)
    if r.status_code != 200:
        return None, f"HTTP {r.status_code}"
    raw = r.json()
    if not isinstance(raw, list):
        return [], None
    return [next(iter(w.values())) for w in raw if isinstance(w, dict) and w], None


def get_cache_activity(conn: Connection, obj_id: str, kind: str) -> tuple[int | None, str, str | None]:
    entries, error = _fetch_cache_entries(conn, obj_id, kind)
    if error:
        return None, "", error
    total_hits = sum(int(e.get("hitCount") or 0) for e in entries)
    last_hit = max((e.get("lastHitTime") or "" for e in entries), default="")
    return total_hits, last_hit, None


def _activity_cells(
    hits: int | None, last_hit: str, error: str | None, scope: str = "object"
) -> tuple[str, Any, str]:
    if error:
        return f"N/A — activity lookup failed ({error})", "", ""
    if not hits:
        return f"Not opened recently (nothing currently cached for this {scope})", 0, ""
    last_hit_display = last_hit[:16].replace("T", " ") if last_hit else "unknown"
    times = "time" if hits == 1 else "times"
    return (
        f"Opened {hits} {times} recently — last opened {last_hit_display}",
        hits,
        last_hit or "",
    )


def get_cache_hit_by_chapter(conn: Connection, obj_id: str) -> dict[str, dict] | None:
    entries, error = _fetch_cache_entries(conn, obj_id, "dossier")
    if error:
        return None
    by_chapter: dict[str, dict] = {}
    for e in entries:
        ch = e.get("chapter") or "(unnamed chapter)"
        slot = by_chapter.setdefault(ch, {"hits": 0, "last_hit": ""})
        slot["hits"] += int(e.get("hitCount") or 0)
        hit_time = e.get("lastHitTime") or ""
        if hit_time > slot["last_hit"]:
            slot["last_hit"] = hit_time
    return by_chapter


def build_object_lifecycle_rows(
    conn: Connection,
    reports_raw: list,
    dossiers_raw: list,
    dossiers_meta: list,
    pixelperfect_ids: set | None = None,
    on_object_done: Callable[[], None] | None = None,
) -> list:
    pixelperfect_ids = pixelperfect_ids or set()
    chapters_by_dossier_id = {d["id"].upper(): d.get("chapters", []) for d in dossiers_meta}
    _logger.info(
        "MicroStrategy extraction: object lifecycle pass -- %d reports, %d dossiers",
        len(reports_raw), len(dossiers_raw),
    )
    rows = []
    for obj in reports_raw:
        if obj.get("subtype") in CUBE_SUBTYPES:
            if on_object_done:
                on_object_done()
            continue
        try:
            hits, last_hit, error = get_cache_activity(conn, obj["id"], "report")
        except Exception as e:
            hits, last_hit, error = None, "", str(e)
        activity, times_opened, last_opened = _activity_cells(hits, last_hit, error)
        rows.append([
            conn.project_id, conn.project_name, obj["id"], obj["name"], "Report",
            _get(obj, "date_created", ""), _get(obj, "date_modified", ""),
            NA_NOT_EXPOSED, NA_NOT_EXPOSED, activity, times_opened, last_opened,
        ])
        if on_object_done:
            on_object_done()
    for obj in dossiers_raw:
        obj_type = "Pixel-Perfect Document" if obj["id"].upper() in pixelperfect_ids else "Dossier"
        chapters = chapters_by_dossier_id.get(obj["id"].upper(), [])
        names = [c.get("name") or "" for c in chapters]
        names_confidently_attributable = bool(names) and len(names) == len(set(names)) and all(names)
        try:
            if names_confidently_attributable:
                by_chapter = get_cache_hit_by_chapter(conn, obj["id"])
                if by_chapter is None:
                    raise RuntimeError("activity lookup failed")
                for ch in chapters:
                    name = ch.get("name") or ""
                    info = by_chapter.get(name) or {"hits": 0, "last_hit": ""}
                    activity, times_opened, last_opened = _activity_cells(
                        info["hits"], info["last_hit"], None, scope="chapter"
                    )
                    rows.append([
                        conn.project_id, conn.project_name, obj["id"], obj["name"], obj_type,
                        _get(obj, "date_created", ""), _get(obj, "date_modified", ""),
                        ch.get("key", ""), name, activity, times_opened, last_opened,
                    ])
            else:
                hits, last_hit, error = get_cache_activity(conn, obj["id"], "dossier")
                activity, times_opened, last_opened = _activity_cells(hits, last_hit, error)
                rows.append([
                    conn.project_id, conn.project_name, obj["id"], obj["name"], obj_type,
                    _get(obj, "date_created", ""), _get(obj, "date_modified", ""),
                    NA_NOT_EXPOSED, NA_NOT_EXPOSED, activity, times_opened, last_opened,
                ])
        except Exception as e:
            activity, times_opened, last_opened = _activity_cells(None, "", str(e))
            rows.append([
                conn.project_id, conn.project_name, obj["id"], obj["name"], obj_type,
                _get(obj, "date_created", ""), _get(obj, "date_modified", ""),
                NA_NOT_EXPOSED, NA_NOT_EXPOSED, activity, times_opened, last_opened,
            ])
        if on_object_done:
            on_object_done()
    return rows
