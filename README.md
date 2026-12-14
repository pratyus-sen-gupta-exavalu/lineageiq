# LineageIQ

End-to-end, column-level lineage from Oracle through Databricks (Bronze, Silver, Gold) to Power BI
visuals. A FastAPI backend with a React front end (Tailwind CSS + shadcn/ui), built to run as a Databricks App.
Plan: see the "End-to-End Data Lineage Plan" doc.

```
Oracle --(Lakeflow Connect)--> Bronze -> Silver -> Gold --> Power BI dataset -> report -> visual
        collectors write raw metadata into <catalog>.lineage_metadata
        stitch/ links columns (declared, rules, SQL parse, LLM, sample data) -> lineage_column_map
        graph.py builds lineage_nodes / lineage_edges / lineage_end_to_end
        server.py exposes REST API + web UI;  exporters/ write JSON, PDF, Purview, Collibra
```

## Run it locally (demo data, no Databricks needed)

```
pip install -r requirements-dev.txt
python -m pytest
cd web && npm install && npm run build && cd ..      # builds web/dist (once, or after UI changes)
uvicorn server:app --port 8000                       # http://localhost:8000  (LINEAGEIQ_MODE defaults to demo)
```

For UI work run `uvicorn server:app --port 8000` and `cd web && npm run dev` (Vite proxies `/api` to port 8000).
Swagger docs are at `/api/docs`; the same endpoints can be tried in the app's **API console** tab.

## What the app does

| Tab | Purpose |
| --- | --- |
| + Create lineage | Pick a saved connection (or add one), then a **source system**, a **target system** (Power BI, Tableau or another tool) and a **lineage name** (suggested: "Source → Target"). **Create lineage** opens Map tables → Map columns → Preview → Save. The "Matching & AI" panel (LLM, thresholds) is here too |
| Saved lineage | The connection's lineages (shown only for a saved connection). Click one for **View lineage** (full screen, maximise, ✕ / Esc to close; System, Table or Column view; any saved revision), **Edit lineage** (the same four steps, saved as the next revision) and **Delete lineage**. Empty when nothing is saved |
| Search lineage | Search by **object type** (Table, Column, Power BI semantic model / report / visual / measure, Tableau data source / field, …) and name, in all saved lineages or one; trace upstream, downstream or both; click an edge for method, confidence and reason |
| Dashboard | KPIs (tables, columns, live links, review backlog, % of visuals traced to Oracle, % of source columns in use), links by method, confidence spread, flow between systems, unused source columns, sample-data evidence |
| Impact analysis | Pick an Oracle column and see the Power BI visuals and model fields downstream |
| Export | Step 1 level (object or column), step 2 format (JSON, PDF, Purview, Collibra), optional scope around one item |
| API console | Browse the OpenAPI spec, send requests, copy curl |

Dashboard, Impact analysis and Export have a **Lineage** picker: all saved lineages together, or one.

## REST API

| Endpoint | Purpose |
| --- | --- |
| `GET /api/dashboard`, `GET /api/info`, `GET /api/health` | Numbers for the dashboard, mode and thresholds, readiness |
| `GET /api/nodes?level=&q=` | Items that can start a trace |
| `GET /api/trace?node=&level=&direction=&include_review=` | Table cards and edges around one node |
| `GET /api/edges?level=` | All live links, for external tools |
| `GET /api/overview?level=table\|system` | The whole lineage as table cards, or as a system-to-system flow |
| `GET /api/review`, `POST /api/review/{map_id}` | Pending links of the draft; body `{"decision": "accept"|"reject"}` |
| `GET\|POST /api/connections`, `GET\|PUT\|DELETE /api/connections/{id}`, `POST /api/connections/{id}/activate`, `POST /api/connections/test/{section}` | Saved connections (secrets masked) |
| `GET /api/lineages`, `DELETE /api/lineages/{id}`, `GET /api/versions?lineage=` | Named lineages, delete (soft), saved revisions |
| `POST /api/refresh` | Collect, stitch, rebuild; body `{"sample_matching": true|false|null}` |
| `GET /api/export?level=table|column&format=json|pdf|purview|collibra[&node=&direction=]` | Download an export |

A Databricks App is reached through the workspace's authentication, so external callers send an OAuth bearer token.

## Exports

Only accepted and auto-accepted links are exported. `X-Export-Notes` (and the Export tab) report anything skipped.

| Format | Output | Notes |
| --- | --- | --- |
| JSON | Property graph (nodes, edges, method, confidence) | Canonical format |
| PDF | Page 1: layered lineage diagram; then a table of every link | Diagram shows the 60 best-connected nodes when the graph is bigger |
| Purview | Atlas `{"entities": [...]}` for `POST /datamap/api/atlas/v2/entity/bulk`: one `Process` per link (table level) or per table pair with `columnMapping` (column level) | Assets are referenced by `typeName` + `qualifiedName`, so these must match what Purview scanned |
| Collibra | Zip with `metadata.json` + `lineage.json` (custom technical lineage, batch definition) | Table-level layout is our reading of the format; untested against Collibra |

Purview qualified-name patterns, type names and Collibra asset-type UUIDs are set in `EXPORT_CONFIG` (JSON), for example:

```
{"purview": {"oracle": {"host": "ora-prod:1521", "service": "ERP1"},
             "databricks": {"host": "adb-123.azuredatabricks.net"},
             "powerbi": {"workspace": "Sales"}},
 "collibra": {"oracle_database": "ERP1", "system_names": {"Databricks": "Lakehouse"},
              "asset_types": {"Column": "<uuid>"}}}
```

Defaults are in `exporters/purview.py` and `exporters/collibra.py`; they are assumptions to check against your tenant.

## AI/BI dashboards

AI/BI dashboards read tables and views, not the app. Run `sql/ai_bi_views.sql` (set your catalog and schema) to create
`v_lineage_edges`, `v_lineage_end_to_end` (every visual and model field with its Oracle source columns),
`v_lineage_review`, `v_lineage_method_mix`, `v_lineage_estate` and `v_lineage_source_usage`. Build a dashboard on them and add
a link to the app's URL. The file ends with suggested widget queries.

## Layout

| Path | Purpose |
| --- | --- |
| `server.py` | FastAPI app: REST API, serves `web/dist` |
| `web/` | React + Vite + Tailwind + shadcn/ui front end (`src/pages`, `src/components`) |
| `app.yaml`, `package.json` | Databricks Apps config; the root `build` script installs and builds `web/` on deploy |
| `lineageiq/service.py`, `dashboard.py` | What the API serves: cached graph, traces, dashboard numbers |
| `lineageiq/exporters/` | JSON, PDF, Purview, Collibra |
| `lineageiq/schema.py` | The `lineage_metadata` tables, DDL, node-id helpers |
| `lineageiq/collectors/` | `oracle.py`, `unity_catalog.py`, `powerbi.py`, `sourceiq.py` (each returns `{table: DataFrame}`) |
| `lineageiq/stitch/` | `engine.py` (5 passes), `names.py` (rules), `sqlcols.py` (sqlglot), `profile.py` (sample data) |
| `lineageiq/llm/` | Mosaic AI, OpenAI, Gemini, offline heuristic behind one `complete_json` call |
| `lineageiq/graph.py`, `export.py` | Graph build/trace/end-to-end; property-graph JSON and OpenLineage export |
| `lineageiq/pipeline.py` | collect, stitch, graph; also the entry point for a scheduled Job |
| `sql/ddl.sql`, `sql/ai_bi_views.sql` | Table DDL (generated) and dashboard views |

## Power BI metadata: Source IQ is reused, read-only

Source IQ (`E:\LR 1\source-iq_2`) already extracts Power BI datasets, tables, columns, measures, M sources and
report/visual field usage (`powerbi_extractor.extract_workspace_metadata`). LineageIQ reuses that instead of
duplicating it, and never changes Source IQ: its code is imported in place (no bytecode written) and mapped onto
the `pbi_*` tables by `collectors/sourceiq.py`. Pick the source with `PBI_COLLECTOR`:

| Value | What it does | Needs |
| --- | --- | --- |
| `sourceiq` | Runs Source IQ's extractor live | `SOURCEIQ_PATH`, and either `PBI_TENANT_ID`/`PBI_CLIENT_ID`/`PBI_CLIENT_SECRET` or a device-code sign-in; optional `PBI_WORKSPACES` (names or ids, comma-separated) |
| `sourceiq-json` | Reads Source IQ output you already saved (its `reports.metadata`, one JSON of sheets) | `SOURCEIQ_JSON` (file paths, separated by `;` on Windows) |
| `native` | This project's own Scanner-API collector (`collectors/powerbi.py`) | Service principal with admin-API access |
| `fabric` | Reads semantic-model (TMSL) and report (PBIR) definitions from the workspaces in `PBI_WORKSPACES` (`collectors/fabric.py`); no tenant-admin settings | Contributor on those workspaces; a service principal, or your own account via `python -m lineageiq.pbi_login` (device code; token cached in `.pbi_token_cache.bin`, gitignored) |
| `pbip` | Reads a Power BI Project folder on disk (`collectors/pbip.py`) | `PBIP_PATH` |

Source IQ only needs to be on disk where the job runs. For the Databricks App itself, run the extraction as a Job
(or export to JSON) and let the app read the resulting tables; do not ship Source IQ inside the app.
Only Databricks-sourced tables get a `source_table`; Oracle- or Excel-sourced Power BI tables are left unlinked.

## Sample-data matching (optional, off by default)

Names alone miss columns like `REGION_CD` → `zone`. With `SAMPLE_MATCHING=on` (or the header toggle, or
`python -m lineageiq.pipeline --samples`) LineageIQ reads up to `SAMPLE_ROWS` (default 1000) rows per column in
table pairs it already links, and compares them:

- **Corroborate / contradict:** a rule or AI link whose values overlap gains +0.05; one whose values disagree loses 0.15.
  Links declared by Unity Catalog lineage or the Power BI model stay at 1.0.
- **Data-only links:** among columns still unmatched in a linked table pair, a strong value match (score ≥ 0.80, overlap ≥ 50%)
  creates a `data` link capped at 0.85, so it always arrives unticked for review.
- **Privacy:** only counts, a value pattern, min/max for numeric and date columns, and a hashed bottom-128 sketch are stored
  (`lineage_sample_profile`). Raw text values are never stored. Columns named like `ssn`, `password`, `card`, `salary`,
  `dob` (extend with `SAMPLE_EXCLUDE`) are never read. Columns with fewer than 20 non-null sample values give no evidence.
- Evidence per link is in `lineage_match_evidence`. Samplers: Databricks `TABLESAMPLE`,
  Oracle `FETCH FIRST`, Power BI DAX `TOPN` (needs Build permission); a table that cannot be read just falls back to names.

## LLM options

Set `LLM_PROVIDER` (and `LLM_MODEL`):

- `mosaic`: a Mosaic AI Model Serving endpoint in the workspace, through the Databricks SDK's OpenAI client.
  No external keys, data stays in the workspace. Best for Marketplace installs. Give the app's service
  principal "Can query" on the endpoint.
- `openai`: needs `OPENAI_API_KEY` (use a Databricks secret).
- `gemini`: needs `GEMINI_API_KEY`; uses Google's OpenAI-compatible endpoint.
- `heuristic`: offline word-based matcher for demos and tests.

The LLM only compares columns inside table pairs that are already linked, never the whole catalog.

## Connections, named lineages and the builder

**Saved connections.** A connection is one Databricks workspace and **one Unity Catalog** (lineage works only inside
that catalog), plus the Oracle, Power BI, Tableau and other-tool settings around it. Each is kept in a gitignored
file `connections/<id>.env` (folder: `LINEAGEIQ_CONNECTIONS_DIR`); `.env` keeps only app-wide keys (LLM,
thresholds) and `ACTIVE_CONNECTION`. Secrets are masked in every response. The first start after upgrading moves
the connection keys of `.env` into `connections/default.env` and keeps a backup as `.env.before-connections`.
Saved lineage and Search lineage appear only once a connection is saved.

**Metadata.** Databricks metadata is read **live** from `<catalog>.information_schema` and the lineage system
tables at every start and refresh, and never copied (`uc_columns`, `uc_lineage`, `uc_sql_objects` stay in memory).
Oracle, Power BI, Tableau and other-tool metadata has no information_schema in Databricks, so it is stored in
`<catalog>.lineage_metadata`.

**Named lineages.** One lineage is the whole path Source → Databricks → Target, e.g. "Oracle → Power BI". Create as
many as you like. Each has its own revisions (1, 2, 3 …); revision ids are per lineage, version ids stay global.
The registry is the append-only table `lineage_registry` (created / renamed / deleted events, last one wins).
Versions saved before named lineages form one lineage named after their pairs.

**The builder** (Create lineage and Edit lineage use the same one):

1. **Map tables** (IntelliMap, level 1). Rows of source table chips → target table chips, 1:1, 1:N, N:1 or N:M.
   Chips show the **table name only** (the schema is added when two tables share a name; the full path is in the
   tooltip). Suggestions: declared links (ingestion pipelines, the tables a Power BI model or Tableau data source
   reads; pre-ticked), tables the column suggestions point at, and same-named tables (unticked).
2. **Map columns** (IntelliMap, level 2). One block per ticked table mapping; one row per column mapping with
   type and transformation note. Suggestions at or above the auto-accept threshold are pre-ticked; the rest wait
   unticked under **Needs review**. Rows can be merged and split; unmapped columns are listed under each block.
3. **Preview**. The lineage is shown, not saved yet. Columns can still be renamed and links added or removed.
4. **Save lineage…** asks for the name: **Save** (a new lineage, or the next revision of the one being edited; a
   changed name renames it) or **Save as new lineage** (a copy under a new name; the original is untouched).
   Saved revisions are read-only: every edit call for them returns HTTP 409.

One draft is open at a time per connection: save or discard it before starting another lineage. **Delete lineage**
is a soft delete: it appends a `deleted` event, the lineage disappears from the app, and its saved rows stay in
the append-only tables as history.

**Refresh metadata** re-reads the systems and Databricks' own lineage. It never changes a saved revision and makes
no LLM calls. If a saved lineage uses columns that are no longer found, Saved lineage shows a drift note.
Pairs are configured in `ui_config.json` (`pairs`).

Table mappings are stored with the column mappings (`lineage_mapping_groups.level = 'table'`), saved with each
version, and are not drawn (the graph's table level follows from the columns). Versions saved before the table
level get their table mappings worked out from their column mappings when a new version starts.

**Tableau and other tools.** The connection's **Tableau** section signs in with a personal access token and reads every data
source (published or embedded in a workbook), its fields and the upstream Databricks column of each field from
the Metadata API (read-only); a CSV/JSON export can be used instead. Its **Other system** section takes any tool's
name and a metadata file (CSV or JSON, one row per column: `container, table_name, column_name, data_type,
source_table, source_column`). Both are kept in `bi_tables` / `bi_columns`. Column suggestions: the declared
upstream column (1.0), the same name (0.95), the same name ignoring case and separators (0.80).

API: `GET /api/sessions` (the draft, the lineages, the source and target systems), `POST /api/sessions`
`{name, source, target}` (create) or `{lineage_id}` (edit), `GET|PUT /api/sessions/{id}/pairs/{pair}` (IntelliMap: `tables` holds the table mapping, `groups`
the column blocks; `PUT` takes `{rows: [{sources, targets, transform, selected}], approve}`),
`PUT /api/sessions/{id}/pairs/{pair}/tables` (same body, table node ids; `approve` opens the column mapping),
`POST /api/sessions/{id}/pairs/{pair}/tables/reopen`, `POST /api/sessions/{id}/pairs/{pair}/suggest`,
`POST /api/sessions/{id}/step` `{step: draft|preview}`, `POST /api/sessions/{id}/save` `{name, as_new}`,
`DELETE /api/sessions/{id}` (discard the draft), `GET /api/lineages`, `DELETE /api/lineages/{id}`,
`GET /api/versions?lineage=`. Dashboard, view, trace, impact, nodes, edges, links and export take `?lineage=<id>`
(its latest revision), `?version=N` or `?session=<id>` (the draft's preview); with none they show every saved
lineage together.

The first start after upgrading keeps earlier work and regenerates nothing:
- the Oracle → Databricks draft becomes the open version 1, at the mapping step;
- the Databricks → Power BI draft is kept aside for the version that adds it;
- earlier manual edits belong to version 1.

### Where saved lineage is stored (Databricks, free on the current workspace)

Everything lives in the lineage schema (`LINEAGEIQ_CATALOG`.`LINEAGEIQ_SCHEMA`, e.g. `workspace.lineage_metadata`).

| Table / path | What |
|---|---|
| `lineage_versions` | one row per saved version: pairs, saved at / by, counts, snapshot path |
| `lineage_saved_groups` | the mapping groups (source and target columns, type, transformation) of each version |
| `lineage_saved_nodes`, `lineage_saved_edges` | the full graph of each version, so each version reads on its own |
| `/Volumes/<catalog>/<schema>/lineage_snapshots/v<N>/` | a JSON snapshot of the version (groups, nodes, edges), written by the SQL warehouse |
| `lineage_sessions`, `lineage_mapping_groups`, `lineage_internal` | work in progress: the version being built, its IntelliMap, and Databricks' own lineage |

The four saved tables are created with `TBLPROPERTIES ('delta.appendOnly' = 'true')`. Rows can only be added,
and Delta itself refuses `UPDATE` and `DELETE`, so a saved version cannot be changed, even outside the app. The
app only ever inserts the rows of versions Databricks does not have yet, which makes a re-upload after a restart
safe. Tables made by an older release get their new columns added on start (`ALTER TABLE ... ADD COLUMNS`).

### Fast start: local copy of the lineage tables

Every lineage table is also kept in `.lineageiq_cache/<catalog>.<schema>/` (Parquet, gitignored). The app opens
from that copy at once, even while the SQL warehouse is asleep (it auto-stops when idle and takes up to a minute
to start). Changes are saved locally first and uploaded to Databricks in the background; tables not yet uploaded
are listed in `_unsynced.txt` and uploaded on the next start, so stopping the app never loses them. On start the
app also pulls any table changed in Databricks meanwhile. The copy is **off by default** (`LINEAGEIQ_CACHE_DIR=off`): metadata
is saved in Databricks only. Set `LINEAGEIQ_CACHE_DIR` to a folder to turn the local copy on.

## Editing links in the preview

Click any column in the graph. The details panel (right 25%) lets you:

- **Rename** the column. Only the name LineageIQ shows changes; the column in Oracle, Databricks or Power BI is not touched. "Reset" restores the original name.
- **Add a link** ("Comes from" or "Feeds" another column, with an optional reason). It is drawn like any other link, with method `manual` and confidence 1.00.
- **Remove a link** with the x on it. A link the stitcher or a collector found stays removed after refreshes and is listed under "Removed links" with **Restore**. Removing a manual link simply deletes it.

Edits are made in the **preview** of a version being built (saved versions are read-only) and kept in `lineage_overrides` with that version's session. They are re-applied after every refresh, so they also reach the trace, impact, links, dashboard and exports. API: `GET /api/edits`, `POST /api/edits/link`, `DELETE /api/edits/link`, `PUT /api/edits/name`, `DELETE /api/edits/{id}` (undo).

## End-to-end test data (Oracle -> Databricks -> Power BI)

`samples/` holds a small sales estate that exercises every hop, including Oracle (non-UC) into Unity Catalog:

| Step | What it creates |
|---|---|
| `python samples/databricks/create_sales_demo.py` | `workspace.sales_demo`: raw tables, staging/dim/fact views, a report view and a CTAS table |
| `docker run -d --name lineageiq-oracle -p 1521:1521 -e ORACLE_PASSWORD=<admin pw> -e APP_USER=ERP -e APP_USER_PASSWORD=Erp_pass1 gvenzl/oracle-free:23-slim-faststart`, then `python samples/oracle/create_erp.py` | Oracle schema `ERP` (CUSTOMERS, PRODUCTS, ORDERS) with the same rows; ORDERS uses source names such as `CUST_ID`, `QTY`, `DISC_PCT` |
| `samples/oracle/ingestion_mapping.csv` | Oracle table -> Databricks landing table (`INGESTION_MAPPING_FILE`), standing in for a Lakeflow Connect pipeline, which cannot reach a laptop database |
| `python samples/powerbi/build_pbip.py` | Power BI Project `samples/powerbi/SalesDemo` (semantic model on the Databricks views, 2-page report). Read with `PBI_COLLECTOR=pbip` and `PBIP_PATH`; open the `.pbip` in Power BI Desktop to publish it |
| `python -m lineageiq.pbi_login`, then `python samples/powerbi/publish_pbip.py <workspace_id>` | Publishes that project to a Power BI workspace (Fabric item-definition API), sets the Databricks token as its credential and refreshes it. Then read it with `PBI_COLLECTOR=fabric`, `PBI_WORKSPACES=<workspace_id>` |

`.env` for this test: `ORACLE_DSN=localhost:1521/FREEPDB1`, `ORACLE_USER=ERP`, `ORACLE_SCHEMAS=ERP`,
`INGESTION_MAPPING_FILE=<path>/samples/oracle/ingestion_mapping.csv`, `PBI_COLLECTOR=pbip`, `PBIP_PATH=<path>/samples/powerbi/SalesDemo`.

### Second sample: inventory (Oracle WMS -> workspace.inventory_demo -> Power BI InventoryDemo)

Shaped to exercise the two-level IntelliMap: `WMS.STOCK_EAST` + `WMS.STOCK_WEST` land in one table
`raw_stock_levels` (table N:1), `CONTACT_FIRST` + `CONTACT_LAST` -> `contact_name` (column N:1), `CITY_STATE` ->
`city`, `state` (column 1:N), plus renamed columns (`SUPP_NO` -> `supplier_id`, `FRT_AMT` -> `freight_amount`).

| Step | What it creates |
|---|---|
| `python samples/inventory/create_databricks.py` | `workspace.inventory_demo`: 5 raw tables, staging/dim/fact/report views, CTAS `agg_stock_by_region` |
| `docker exec lineageiq-oracle createAppUser WMS Wms_pass1`, then `python samples/inventory/create_oracle.py` | Oracle schema `WMS` (SUPPLIERS, ITEMS, WAREHOUSES, STOCK_EAST, STOCK_WEST, PURCHASE_ORDERS), readable by `ERP` |
| `samples/inventory/ingestion_mapping.csv` | WMS table -> landing table (its rows are also in `samples/oracle/ingestion_mapping.csv`, the configured file) |
| `python samples/inventory/build_pbip.py`, then `python samples/powerbi/publish_pbip.py <workspace_id> InventoryDemo samples/inventory/InventoryDemo` | Power BI project `InventoryDemo` (6 tables, 2 pages) published and refreshed |

`.env`: `ORACLE_SCHEMAS=ERP,WMS`.

## Deploy to Databricks Apps

1. Create the app and attach a SQL warehouse resource named `sql-warehouse`.
2. Upload this folder (`databricks sync` or the bundle of your choice) and deploy. `app.yaml` sets the command and env;
   Databricks installs `requirements.txt` and runs the root `npm run build`, which builds `web/`. Databricks Apps supports
   a Node.js front end with a Python back end, so no separate front-end host is needed.
3. Grant the app's service principal: `USE CATALOG`/`CREATE SCHEMA` (or a pre-made `lineage_metadata` schema with `ALL PRIVILEGES`),
   `SELECT` on `system.access.column_lineage`, and `SELECT` on `information_schema` of the catalogs to scan.
4. Schedule `python -m lineageiq.pipeline` as a Job (nightly) with the Oracle and Power BI env vars from `config.py`,
   stored as secrets.

## Databricks Marketplace

Databricks announced Apps on Databricks Marketplace as a public preview, where a provider publishes once
and customers install and run the app in their own workspace; provider apps ship as closed-source containers.
Community threads disagree on whether third-party providers can publish apps yet, so confirm eligibility
with Databricks (partner or Marketplace provider program) before planning a date. Things to prepare:

- Provider profile and Marketplace listing (name, description, icon, terms).
- A packaged app that needs nothing from your environment: no hard-coded workspace, catalog or warehouse; the warehouse
  comes from the `sql-warehouse` resource; `mosaic` is the default LLM so customers need no outside keys.
- Customer-side setup screen or doc for Oracle and Power BI credentials (secrets) and the grants above.
- Consumer-side data stays in their workspace; do not send metadata to any vendor endpoint.

## Not yet verified against live systems

Oracle, Unity Catalog, Lakeflow (SDK field names), Power BI Scanner/Fabric calls, `databricks-sql-connector`
parameterised inserts, and the Marketplace packaging have not been run against real services. The stitching,
graph, parsers, exporters, API and UI are covered by `tests/` and a headless browser run on demo data. The Purview and
Collibra files follow the vendors' documented formats but have not been imported into either product.


## What changed in 1.1

- **Settings is the first tab.** Set up the environment there (mode, Databricks, Oracle, Power BI, LLM, matching) with Save and Test connection per section; secrets are masked and kept in `.env`. Unset fields show the value actually in use.
- **Faster refresh.** Refresh runs as a background job with live progress (`POST /api/refresh`, poll `GET /api/refresh`). Metadata tables are read once and cached, only tables that changed are written back, Oracle and Power BI are collected side by side, one warehouse connection is reused, and LLM answers are cached on disk (`LINEAGEIQ_CACHE_DIR`, `LINEAGEIQ_LLM_CACHE=off` to disable). The page opens at once; data loads in the background.
- **Databricks-style lineage graph is back** (Explorer, "Lineage graph"): table cards, column lists, transform nodes, hops, `+` to expand, dashed amber links for review. `GET /api/view/html` serves it as a standalone page. "Column trace" keeps the new React trace view.
- **Everything from the earlier dashboard is back:** status bar (mode, connection, catalog.schema, LLM, thresholds), last-run metrics, impact analysis counts, review cards with evidence plus the table of all stitched links, JSON, OpenLineage, PDF, Purview and Collibra export.
- **Nothing hard-wired.** Systems, colours, link methods, impact node types, graph defaults, setting choices and ranges live in `lineageiq/ui_config.json` (override with `LINEAGEIQ_UI_CONFIG`) and reach the UI through `GET /api/config`. Thresholds, catalogs, workers and sampling come from settings / environment.
