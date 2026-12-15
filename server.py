"""LineageIQ web app: FastAPI REST API plus the built React front end (web/dist).

    uvicorn server:app --port 8000            # http://localhost:8000
    docs: /api/docs
"""

from __future__ import annotations

import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from lineageiq import connections as CON
from lineageiq import settings as SET
from lineageiq.exporters import FORMATS
from lineageiq.service import LineageService
from lineageiq.sessions import Locked

Level = Literal["table", "column"]
Direction = Literal["upstream", "downstream", "both"]


def _scope(lineage: str | None = Query(None, description="A saved lineage (its latest version)"),
           version: int | None = Query(None, ge=1, description="One saved version (global id)"),
           session: str | None = Query(None, description="The preview of a draft being built")):
    """What a graph request looks at. Omitted: every saved lineage of the connection together."""
    return LineageService.scope(lineage, version, session)


SCOPE = Depends(_scope)

if os.environ.get("LINEAGEIQ_MODE", "demo") != "demo":
    CON.migrate_env()  # first start: the connection in .env becomes a saved connection; else load the active one
svc = LineageService()


@asynccontextmanager
async def lifespan(_: FastAPI):
    svc.warm()  # loads in the background: the page opens at once
    yield


app = FastAPI(lifespan=lifespan, title="LineageIQ API", version=svc.ui["app"]["version"],
              docs_url="/api/docs", openapi_url="/api/openapi.json",
              description="End-to-end lineage: Oracle, Lakeflow Connect, Unity Catalog, Power BI.")
if os.environ.get("LINEAGEIQ_CORS_ORIGINS"):
    from fastapi.middleware.cors import CORSMiddleware

    app.add_middleware(CORSMiddleware, allow_origins=os.environ["LINEAGEIQ_CORS_ORIGINS"].split(","),
                       allow_methods=["*"], allow_headers=["*"])


def _need() -> None:
    if not svc.connected and svc.cfg.mode != "demo":
        raise HTTPException(503, f"Not connected to Databricks: {svc.store_error or 'check Settings'}")


class Decision(BaseModel):
    decision: Literal["accept", "reject"]


class RefreshBody(BaseModel):
    sample_matching: bool | None = None


class SettingsUpdate(BaseModel):
    values: dict[str, str] = Field(description="Env var -> value. Send a secret back as the mask to keep it.")


# ── system ────────────────────────────────────────────────────────────────────
@app.get("/api/health", tags=["system"])
def health():
    return {"status": "ok", "ready": svc.has_data(), "version": app.version}


@app.get("/api/config", tags=["system"], summary="Display configuration: systems, colours, methods, graph defaults")
def config():
    return svc.config()


@app.get("/api/status", tags=["system"], summary="Mode, connection, last run and the refresh job")
def status():
    return svc.status()


@app.get("/api/info", tags=["system"], include_in_schema=False)
def info():
    return svc.status()


@app.post("/api/refresh", tags=["system"], status_code=202,
          summary="Start a background refresh (re-reads settings, collects, stitches, rebuilds)")
def refresh(body: RefreshBody | None = None):
    return svc.start_refresh(True, body.sample_matching if body else None)


@app.get("/api/refresh", tags=["system"], summary="Refresh progress")
def refresh_status():
    return {**svc.job, "last_run": svc.last_run}


@app.post("/api/reload", tags=["system"], summary="Reconnect with the current settings (no collection)")
def reload():
    svc.connect()
    svc.warm()
    return svc.status()


# ── settings ──────────────────────────────────────────────────────────────────
@app.get("/api/settings", tags=["settings"], summary="App-wide settings: LLM and matching (secrets masked)")
def get_settings():
    app_wide = {k: v for k, v in SET.get_settings().items() if k not in CON.SECTIONS}  # connections: /api/connections
    return {"sections": app_wide, "mask": SET.MASK, "secrets": sorted(SET.SECRETS),
            "llm_model_defaults": SET.LLM_MODEL_DEFAULTS,
            "effective": svc.effective_settings()}


@app.put("/api/settings", tags=["settings"], summary="Save app-wide settings (LLM, matching) to .env")
def put_settings(body: SettingsUpdate):
    bad = set(body.values) & set(CON.KEYS)
    if bad:
        raise HTTPException(400, f"Connection settings are saved with the connection: {', '.join(sorted(bad))}")
    try:
        written = SET.update_settings(body.values)
    except ValueError as e:
        raise HTTPException(400, str(e))
    svc.reload_config()  # thresholds and LLM are picked up without reconnecting
    return {"written": written, "status": svc.status()}


@app.post("/api/settings/test/{section}", tags=["settings"], summary="Test the LLM settings (unsaved values allowed)")
def test_settings(section: Literal["llm"], body: SettingsUpdate | None = None):
    return SET.test_connection(section, body.values if body else None)


# ── connections ───────────────────────────────────────────────────────────────
class ConnectionBody(BaseModel):
    name: str = Field("", max_length=120, description="Display name (required when creating)")
    values: dict[str, str] = Field(default_factory=dict, description="Env var -> value; a secret sent back as the mask is kept")


def _con(fn, *args):
    try:
        return fn(*args)
    except KeyError as e:
        raise HTTPException(404, f"Unknown connection: {e.args[0] if e.args else ''}")
    except ValueError as e:
        raise HTTPException(400, str(e))


def _switch() -> None:
    """Reconnect to the active connection in the background (the response comes back at once)."""
    svc.loading = True
    threading.Thread(target=lambda: (svc.connect(), svc.warm()), daemon=True).start()


@app.get("/api/connections", tags=["connections"], summary="Saved connections (one Databricks workspace + Unity Catalog each)")
def list_connections():
    return {"connections": CON.list_all(), "active": CON.active_id(), "mask": SET.MASK, "secrets": sorted(SET.SECRETS),
            "sections": {s: SET.SECTIONS[s] for s in CON.SECTIONS}}


@app.get("/api/connections/{cid}", tags=["connections"], summary="One connection's settings (secrets masked)")
def get_connection(cid: str):
    return _con(CON.masked, cid)


@app.post("/api/connections", tags=["connections"], summary="Save a new connection and make it the active one")
def create_connection(body: ConnectionBody):
    cid = _con(CON.create, body.name, body.values)
    CON.activate(cid)
    _switch()
    return {"id": cid, "connections": CON.list_all()}


@app.put("/api/connections/{cid}", tags=["connections"], summary="Change a saved connection")
def update_connection(cid: str, body: ConnectionBody):
    vals = dict(body.values)
    if body.name:
        vals[CON.NAME] = body.name
    changed = _con(CON.update, cid, vals)
    if cid == CON.active_id() and set(changed) - {CON.NAME}:
        _switch()
    return {"changed": changed, "connections": CON.list_all()}


@app.delete("/api/connections/{cid}", tags=["connections"], summary="Delete a saved connection (its lineages stay in Databricks)")
def delete_connection(cid: str):
    was = cid == CON.active_id()
    _con(CON.delete, cid)
    if was:
        _switch()
    return {"connections": CON.list_all()}


@app.post("/api/connections/{cid}/activate", tags=["connections"], summary="Work in this connection (its saved lineages)")
def activate_connection(cid: str):
    _con(CON.activate, cid)
    _switch()
    return {"active": cid, "status": svc.status()}


@app.post("/api/connections/schemas", tags=["connections"], summary="Schema names of a connection's Unity Catalog (for the schema picker)")
def connection_schemas(body: SettingsUpdate | None = None, connection: str | None = None):
    try:
        return {"schemas": _con(CON.schemas, body.values if body else {}, connection)}
    except HTTPException:
        raise
    except Exception as e:  # warehouse asleep, bad token ...
        raise HTTPException(400, str(e)[:300])


@app.post("/api/connections/test/{section}", tags=["connections"],
          summary="Test one system of a connection: a saved one (connection=id) or a new one (form values only)")
def test_connection(section: Literal["databricks", "oracle", "sourcedb", "powerbi", "tableau", "other"], body: SettingsUpdate | None = None,
                    connection: str | None = None):
    return _con(CON.test, section, body.values if body else {}, connection)


# ── lineage ───────────────────────────────────────────────────────────────────
@app.get("/api/dashboard", tags=["dashboard"], summary="KPIs, link quality, coverage and review backlog")
def dashboard(scope=SCOPE):
    return _edit(svc.dashboard, scope)


@app.get("/api/view", tags=["graph"], summary="Cards, column lists and links for the Databricks-style graph")
def view(include_review: bool = False, scope=SCOPE):
    return _edit(svc.view, include_review, scope)


@app.get("/api/view/html", tags=["graph"], response_class=HTMLResponse,
         summary="The interactive Databricks-style lineage graph as a self-contained page")
def view_html(focus: str | None = None, hops: int = Query(1, ge=1, le=99), include_review: bool = False,
              scope=SCOPE):
    return HTMLResponse(_edit(svc.view_html, focus, hops, include_review, scope))


@app.get("/api/nodes", tags=["graph"], summary="Search nodes by name or id")
def nodes(q: str = "", level: Level | None = None, system: str | None = None, limit: int = Query(50, ge=1, le=5000),
          options: bool = False, scope=SCOPE):
    if options:  # node picker list: connected nodes only, labelled with their table
        return _edit(svc.node_options, level or "column", q, scope)
    return _edit(svc.search, q, level, system, limit, scope)


@app.get("/api/nodes/{node_id:path}", tags=["graph"], summary="One node with its direct upstream and downstream")
def node(node_id: str, scope=SCOPE):
    n = _edit(svc.node, node_id, scope)
    if n is None:
        raise HTTPException(404, f"Unknown node: {node_id}")
    return n


@app.get("/api/trace", tags=["graph"], summary="Everything upstream, downstream or both of a table or column")
def trace(node: str, level: Level = "column", direction: Direction = "both", include_review: bool = False,
          scope=SCOPE):
    return _edit(svc.trace, node, level, direction, include_review, scope)


@app.get("/api/overview", tags=["graph"], summary="The whole lineage at table level, or as a system-to-system flow")
def overview(level: Literal["table", "system"] = "table", include_review: bool = False, scope=SCOPE):
    return _edit(svc.overview, level, include_review, scope)


@app.get("/api/impact", tags=["graph"], summary="Downstream impact, with the Power BI visuals and measures reached")
def impact(node: str, scope=SCOPE):
    return _edit(svc.impact, node, scope)


@app.get("/api/edges", tags=["graph"], summary="All live links at one level (for external tools)")
def edges(level: Level = "column", scope=SCOPE):
    return _edit(svc.edges_list, level, scope)


@app.get("/api/links", tags=["review"], summary="Every stitched column link")
def links(scope=SCOPE):
    return _edit(svc.links, scope)


# ── review ────────────────────────────────────────────────────────────────────
@app.get("/api/review", tags=["review"], summary="Suggestions of the version being built that wait for a decision")
def review(include_decided: bool = False):
    _need()
    return svc.review(include_decided)


@app.post("/api/review/{map_id}", tags=["review"],
          summary="Accept (tick) or reject (untick) a suggested mapping of the version being built")
def decide(map_id: str, body: Decision):
    return _edit(svc.decide, map_id, body.decision == "accept")


# ── lineage versions: map -> preview -> save (sessions) ─────────────────────────
class GroupRow(BaseModel):
    group_id: str = Field("", description="Id of the mapping group this row came from (empty for a new row)")
    sources: list[str] = Field(default_factory=list, description="Source column node ids (one or more)")
    targets: list[str] = Field(default_factory=list, description="Target column node ids (one or more)")
    transform: str = Field("", max_length=500, description="How the sources become the targets (optional note)")
    selected: bool = Field(False, description="Ticked: goes into the lineage")


class GroupsSave(BaseModel):
    rows: list[GroupRow]
    approve: bool = Field(False, description="True: approve and create the lineage preview. False: save as a draft")


class SessionStart(BaseModel):
    lineage_id: str | None = Field(None, description="Edit this saved lineage, or add a direction to it with source / target (omit to create a new one)")
    name: str = Field("", max_length=120, description="New lineage: its name (default 'Source → Target')")
    source: str = Field("", description="The source system, e.g. Oracle; empty or Databricks when Databricks is the start")
    target: str = Field("", description="The target system, e.g. Power BI; empty or Databricks when Databricks is the end")


class SaveBody(BaseModel):
    name: str | None = Field(None, max_length=120, description="Lineage name (a changed name renames it)")
    as_new: bool = Field(False, description="Save as: store a copy as a new lineage under `name`")


class PairName(BaseModel):
    name: str = Field("", max_length=120, description="Name of this part of the lineage; empty = the default")


class StepBody(BaseModel):
    step: Literal["draft", "preview"]


@app.get("/api/sessions", tags=["versions"],
         summary="The version being built (if any), saved versions, and the pairs a new version can add")
def get_session():
    return _edit(svc.session)


@app.post("/api/sessions", tags=["versions"],
          summary="Create a lineage (name, source, target) or edit a saved one (lineage_id): opens Map tables")
def start_session(body: SessionStart):
    return _edit(svc.start_session, body.lineage_id, body.name, body.source, body.target)


@app.get("/api/sessions/{sid}/pairs/{pair_id}", tags=["versions"],
         summary="IntelliMap of one pair: linked tables, mapping groups (1:1, 1:N, N:1, N:M), unmapped columns")
def session_map(sid: str, pair_id: str):
    return _edit(svc.session_map, sid, pair_id)


@app.post("/api/sessions/{sid}/pairs/{pair_id}/suggest", tags=["versions"], status_code=202,
          summary="Suggest mappings for a pair (background job; earlier decisions are kept)")
def suggest(sid: str, pair_id: str):
    return _edit(svc.start_suggest, sid, pair_id)


@app.put("/api/sessions/{sid}/pairs/{pair_id}", tags=["versions"],
         summary="Save the IntelliMap of a pair (approve=true: create the lineage preview)")
def save_groups(sid: str, pair_id: str, body: GroupsSave):
    return _edit(svc.save_groups, sid, pair_id, [r.model_dump() for r in body.rows], body.approve)


@app.put("/api/sessions/{sid}/pairs/{pair_id}/tables", tags=["versions"],
         summary="Save the table mapping of a pair (sources/targets are table node ids; approve=true opens its column mapping)")
def save_tables(sid: str, pair_id: str, body: GroupsSave):
    return _edit(svc.save_tables, sid, pair_id, [r.model_dump() for r in body.rows], body.approve)


@app.post("/api/sessions/{sid}/pairs/{pair_id}/tables/reopen", tags=["versions"],
          summary="Go back to the table mapping of a pair (column mappings are kept)")
def reopen_tables(sid: str, pair_id: str):
    return _edit(svc.reopen_tables, sid, pair_id)


@app.put("/api/sessions/{sid}/pairs/{pair_id}/name", tags=["versions"], summary="Name one part of the lineage (e.g. source -> Databricks)")
def set_pair_name(sid: str, pair_id: str, body: PairName):
    return _edit(svc.set_pair_name, sid, pair_id, body.name)


@app.post("/api/sessions/{sid}/step", tags=["versions"], summary="Go to preview, or back to mapping")
def set_step(sid: str, body: StepBody):
    return _edit(svc.set_step, sid, body.step)


@app.post("/api/sessions/{sid}/save", tags=["versions"],
          summary="Save the previewed lineage as a new version: stored append-only in Databricks, then locked")
def save_version(sid: str, body: SaveBody | None = None):
    body = body or SaveBody()
    return _edit(svc.save_version, sid, body.name, body.as_new)


@app.delete("/api/sessions/{sid}", tags=["versions"], summary="Discard the version being built (not saved yet)")
def discard_session(sid: str):
    return _edit(svc.discard, sid)


@app.get("/api/versions", tags=["versions"], summary="Saved lineage versions, newest first")
def versions(lineage: str | None = None):
    return _edit(svc.versions, lineage)


@app.get("/api/lineages", tags=["versions"], summary="The connection's saved lineages (and the draft being built)")
def lineages():
    return _edit(svc.lineages)


@app.delete("/api/lineages/{lineage_id}", tags=["versions"],
            summary="Delete a saved lineage: hidden from then on; its saved rows stay in the append-only tables")
def delete_lineage(lineage_id: str):
    return _edit(svc.delete_lineage, lineage_id)


# ── manual edits (Lineage Explorer) ──────────────────────────────────────────
class LinkEdit(BaseModel):
    source: str = Field(description="Upstream column node id")
    target: str = Field(description="Downstream column node id")
    note: str = Field("", max_length=500, description="Why the link exists (shown as its reason)")


class RenameEdit(BaseModel):
    name: str = Field(max_length=200, description="Name LineageIQ shows for the column; empty resets it")


def _edit(fn, *args):
    """Call the service, mapping errors to HTTP: unknown -> 404, invalid -> 400, saved (locked) -> 409."""
    _need()
    try:
        return fn(*args)
    except Locked as e:
        raise HTTPException(409, str(e))
    except PermissionError as e:
        raise HTTPException(409, str(e))
    except KeyError as e:
        raise HTTPException(404, f"Not found: {e.args[0] if e.args else ''}")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/edits", tags=["edits"], summary="Manual edits made in the Lineage Explorer")
def list_edits():
    _need()
    return svc.overrides()


@app.post("/api/edits/link", tags=["edits"], summary="Add a column-to-column link (method 'manual'; kept across refreshes)")
def add_link(body: LinkEdit):
    return _edit(svc.add_link, body.source, body.target, body.note)


@app.delete("/api/edits/link", tags=["edits"], summary="Remove a link (undoes a manual one; hides a found one)")
def remove_link(source: str, target: str):
    return _edit(svc.remove_link, source, target)


@app.put("/api/edits/name", tags=["edits"], summary="Rename a column in LineageIQ (the source system is not changed)")
def rename(node: str, body: RenameEdit):
    return _edit(svc.rename, node, body.name)


@app.delete("/api/edits/{override_id}", tags=["edits"], summary="Undo one manual edit")
def undo_edit(override_id: str):
    return _edit(svc.undo, override_id)


# ── export ────────────────────────────────────────────────────────────────────
@app.get("/api/export/formats", tags=["export"])
def export_formats():
    return {"levels": svc.config()["levels"], "formats": [{"id": k, "label": v[0]} for k, v in FORMATS.items()]}


@app.get("/api/export", tags=["export"], summary="Download lineage: pick the level first, then the format")
def export(level: Level, format: str = Query(..., description="json | openlineage | pdf | purview | collibra"),
           node: str | None = None, direction: Direction = "both", include_review: bool = False,
           scope=SCOPE):
    _need()
    if format not in FORMATS:
        raise HTTPException(400, f"format must be one of {sorted(FORMATS)}")
    if node and node not in _edit(svc._node_records, scope):
        raise HTTPException(404, f"Unknown node: {node}")
    res = _edit(svc.exports, level, format, node, direction, include_review, scope)
    return Response(res.data, media_type=res.mime, headers={
        "Content-Disposition": f'attachment; filename="{res.filename}"',
        "X-Export-Notes": " | ".join(res.notes)[:900].encode("ascii", "replace").decode(),
        "Access-Control-Expose-Headers": "X-Export-Notes, Content-Disposition"})


DIST = Path(__file__).parent / "web" / "dist"
if DIST.exists():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api"):
            raise HTTPException(404, "Not found")
        f = DIST / path
        return FileResponse(f if path and f.is_file() else DIST / "index.html")
else:
    @app.get("/", include_in_schema=False)
    def no_ui():
        return {"message": "API is running. Build the UI with `cd web && npm install && npm run build`; API docs at /api/docs."}
