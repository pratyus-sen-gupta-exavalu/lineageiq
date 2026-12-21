# LineageIQ

Column-level lineage from a source system (Oracle or another SQL database) through Databricks Unity Catalog to a
reporting tool (Power BI, Tableau, MicroStrategy or another tool). You map tables and columns with IntelliMap
(rules plus optional AI scoring), preview the result and save it as a named, versioned lineage. A FastAPI backend with a
React front end (Tailwind CSS + shadcn/ui), built to run as a Databricks App.

```
Oracle --(Lakeflow Connect)--> Bronze -> Silver -> Gold --> Power BI dataset -> report -> visual
        collectors write raw metadata into <catalog>.lineage_metadata
        stitch/ links columns (declared, rules, SQL parse, LLM, sample data) -> lineage_column_map
        graph.py builds lineage_nodes / lineage_edges / lineage_end_to_end
        server.py exposes REST API + web UI;  exporters/ write JSON, PDF, Purview, Collibra
```

## Run it

```
pip install -r requirements.txt
cd web && npm install && npm run build && cd ..      # builds web/dist (once, or after UI changes)
uvicorn server:app --port 8000                       # then open the app and add your Databricks connection
```

The app reads all metadata live from the platforms you connect (Databricks, Oracle or another SQL database, Power BI,
Tableau, MicroStrategy) and saves lineages only in your Databricks workspace. Nothing is bundled or read from this repo.
For UI work run `uvicorn server:app --port 8000` and `cd web && npm run dev` (Vite proxies `/api` to port 8000).
Swagger docs are at `/api/docs`; the same endpoints can be tried in the app's **API console** tab.

## What the app does

| Tab | Purpose |
| --- | --- |
| + Create lineage | Choose **Create new lineage** or **Create from existing lineage**. Then pick a saved connection (or add one), a **lineage name** (required), a **Source** and a **Target** (both start empty). Source can be Oracle, another SQL database or Databricks / Unity Catalog; Target can be Databricks, Power BI, Tableau, MicroStrategy or another tool. When a side is Unity Catalog, pick its **schema**. **Create lineage** opens Map tables → Map columns → Preview → Save. The "Matching & AI" panel (LLM, thresholds) is here too |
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
| `lineageiq/collectors/` | `oracle.py`, `sqlsource.py`, `unity_catalog.py`, `powerbi.py`, `fabric.py`, `powerbi_sheets.py`, `tableau.py`, `microstrategy.py`, `bi_file.py`, and `extractors/` (the built-in Power BI and MicroStrategy extractors); each returns `{table: DataFrame}` |
| `lineageiq/stitch/` | `engine.py` (5 passes), `names.py` (rules), `sqlcols.py` (sqlglot), `profile.py` (sample data) |
| `lineageiq/llm/` | Mosaic AI, OpenAI, Gemini, offline heuristic behind one `complete_json` call |
| `lineageiq/graph.py`, `export.py` | Graph build/trace/end-to-end; property-graph JSON and OpenLineage export |
| `lineageiq/pipeline.py` | collect, stitch, graph; also the entry point for a scheduled Job |
| `sql/ddl.sql`, `sql/ai_bi_views.sql` | Table DDL (generated) and dashboard views |

## Supported platforms

| Platform | How it is read | Needs |
| --- | --- | --- |
| Databricks Unity Catalog | Live: `information_schema`, lineage system tables, views, Lakeflow pipelines | Workspace host, token, SQL warehouse, catalog; optional `UC_SCHEMAS` to limit schemas |
| Oracle | Live (`python-oracledb`) | `ORACLE_DSN`, user, password, `ORACLE_SCHEMAS` |
| Other SQL databases | Live through SQLAlchemy: PostgreSQL, MySQL, MariaDB, SQL Server, Snowflake, Redshift, Db2, Teradata, Trino, ClickHouse, SAP HANA, Vertica, BigQuery, or any SQLAlchemy URL | `SRCDB_*` settings and the engine's Python driver installed on the server |
| Power BI | Live (see below) | Service principal or your own sign-in |
| Tableau | Live, Metadata API | `TABLEAU_SERVER`, `TABLEAU_SITE`, personal access token |
| MicroStrategy | Live, built-in extractor | `MSTR_*` settings, `mstrio-py` |
| Looker, Qlik Sense, Metabase, Superset, Sigma, ThoughtSpot, Domo, Cognos, SSRS, QuickSight, Mode, Redash, Grafana, any other | A metadata file you provide (CSV or JSON, one row per column) | `OTHER_SYSTEM_NAME`, `OTHER_METADATA_FILE` |

Reading needs an account with permission on that platform. A link to Unity Catalog appears only when a reporting-tool field's
source matches a Unity Catalog table; plain databases give structure (schemas, tables, columns, keys), not lineage inside the database.
Nothing is bundled with this repository: all metadata comes from the systems you connect.

## Power BI metadata

LineageIQ ships its own extractors under `lineageiq/collectors/extractors/`: Power BI (`powerbi_extractor.py`, with `powerbi_report_definition.py`) and MicroStrategy (`mstr_extraction/`): datasets,
tables, columns, measures, M sources and the fields each report visual uses. Nothing is read from outside this
repository. `collectors/powerbi_sheets.py` maps what it returns onto the `pbi_*` tables. Pick the source with `PBI_COLLECTOR`:

| Value | What it does | Needs |
| --- | --- | --- |
| `extractor` | Runs the built-in extractor live | Either `PBI_TENANT_ID`/`PBI_CLIENT_ID`/`PBI_CLIENT_SECRET` or a device-code sign-in; optional `PBI_WORKSPACES` (names or ids, comma-separated) |
| `native` | This project's own Scanner-API collector (`collectors/powerbi.py`) | Service principal with admin-API access |
| `fabric` | Reads semantic-model (TMSL) and report (PBIR) definitions from the workspaces in `PBI_WORKSPACES` (`collectors/fabric.py`); no tenant-admin settings | Contributor on those workspaces; a service principal, or your own account via `python -m lineageiq.pbi_login` (device code; token cached in `.pbi_token_cache.bin`, gitignored) |

Only Databricks-sourced tables get a `source_table`; Oracle- or Excel-sourced Power BI tables are left unlinked.

### MicroStrategy and other BI tools

Choose **MicroStrategy** as the Target (it runs as the "Other tool" slot with `OTHER_COLLECTOR=microstrategy`): the built-in extractor (`collectors/extractors/mstr_extraction`, mapped by
`collectors/microstrategy.py`) signs in with `MSTR_URL`, `MSTR_USER`, `MSTR_PASSWORD` (`MSTR_LOGIN_MODE`, default 1) and reads the project
`MSTR_PROJECT_ID`: its datasets, fields and the warehouse tables and columns they read, which are lined up with Unity Catalog. It needs the
`mstrio-py` package. Any other tool (Looker, Qlik, Metabase ...) is described in a metadata file (`OTHER_METADATA_FILE`).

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
thresholds) and `ACTIVE_CONNECTION`. Secrets are masked in every response. A new connection is named
`<catalog> · <host>` automatically. Saved lineage and Search lineage appear only once a connection is saved.
Everything the app stores in Databricks (saved lineages, drafts and the collected Oracle / Power BI / Tableau / other-tool metadata) is
kept in one place, which is not a screen setting: the schema `LINEAGEIQ_SCHEMA` (default `lineage_metadata`) inside the connection's own catalog. The app never creates or uses another catalog.
Edit that line in `.env` and restart to use another schema in the same catalog; a new schema starts empty and the old tables stay where they are. Unity Catalog metadata is never stored: it is read live from `information_schema`.

**Metadata.** Databricks metadata is read **live** from `<catalog>.information_schema` and the lineage system
tables at every start and refresh, and never copied (`uc_columns`, `uc_lineage`, `uc_sql_objects` stay in memory).
Oracle, Power BI, Tableau and other-tool metadata has no information_schema in Databricks, so it is stored in
`<catalog>.lineage_metadata`.

**Named lineages.** One lineage is the whole path Source → Databricks → Target, e.g. "Oracle → Power BI". Create as
many as you like. Each has its own revisions (1, 2, 3 …); revision ids are per lineage, version ids stay global.
The registry is the append-only table `lineage_registry` (created / renamed / deleted events, last one wins).
Versions saved before named lineages form one lineage named after their pairs.

**Building a lineage in phases.** A lineage can cover one direction only, for example Oracle → Databricks first and
Databricks → Power BI later. Rules in **Create from existing lineage**:

- Saved lineage names appear in both the Source and the Target list, together with the systems (only in this flow).
- A reporting tool (Power BI, Tableau, MicroStrategy, another tool) can only be a Target, never a Source.
- A lineage that ends at a reporting tool is an end point: nothing can be added after it. A lineage that ends at Unity
  Catalog can be extended with a Target; one that has no source can be given a Source.
- Adding a side creates a **new, separately named lineage**; the original stays untouched. The saved part keeps its
  original name on the tabs and the new part takes the name you typed.
- Both Source and Target may be Databricks (Unity Catalog → Unity Catalog).
- Saved lineages that miss a side show an **Add lineage** button.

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

Unity Catalog metadata is read live when the app starts. Reading never changes a saved revision and
makes no LLM calls. If a saved lineage uses columns that are no longer found in Unity Catalog (inside the schemas in
scope), Saved lineage shows a drift note once the live read has finished.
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


## Editing links in the preview

Click any column in the graph. The details panel (right 25%) lets you:

- **Rename** the column. Only the name LineageIQ shows changes; the column in Oracle, Databricks or Power BI is not touched. "Reset" restores the original name.
- **Add a link** ("Comes from" or "Feeds" another column, with an optional reason). It is drawn like any other link, with method `manual` and confidence 1.00.
- **Remove a link** with the x on it. A link the stitcher or a collector found stays removed after refreshes and is listed under "Removed links" with **Restore**. Removing a manual link simply deletes it.

Edits are made in the **preview** of a version being built (saved versions are read-only) and kept in `lineage_overrides` with that version's session. They are re-applied after every refresh, so they also reach the trace, impact, links, dashboard and exports. API: `GET /api/edits`, `POST /api/edits/link`, `DELETE /api/edits/link`, `PUT /api/edits/name`, `DELETE /api/edits/{id}` (undo).

## Deploy to Databricks Apps

1. Create the app and attach a SQL warehouse resource named `sql-warehouse`.
2. Create two things once and name them in `app.yaml`:
   - a Unity Catalog **volume** for `LINEAGEIQ_STATE_DIR` (for example `/Volumes/main/lineage_metadata/app_state`) and give the app's service
     principal `READ VOLUME` and `WRITE VOLUME` on it. Users' saved connections are kept there: a Databricks App's own disk is wiped on every restart;
   - a **secret** resource named `lineageiq-secret-key` holding any long random passphrase (`LINEAGEIQ_SECRET_KEY`). It encrypts the tokens and
     passwords inside the saved connections. Keep the passphrase: connections saved with it cannot be read without it.
3. Upload this folder (`databricks sync` or the bundle of your choice) and deploy. `app.yaml` starts `gateway:app` and sets the env;
   Databricks installs `requirements.txt` and runs the root `npm run build`, which builds `web/`.
4. Grant the identity that each connection's token belongs to: `USE CATALOG`, `CREATE SCHEMA` (or a pre-made storage schema with `ALL PRIVILEGES`),
   `SELECT` on `system.access.column_lineage`, and `SELECT` on `information_schema` of the catalogs to scan.
5. Optional: schedule `python -m lineageiq.pipeline` as a Job (nightly) with the source env vars from `config.py`, stored as secrets.

**Several users.** `gateway.py` gives every signed-in user (Databricks Apps sends their name in `X-Forwarded-Email`) a private copy of the
app in its own process: their own saved connections, active connection, drafts, settings and Power BI sign-in. Nobody sees or changes another
person's connections. A copy starts on a user's first request (a few seconds), stops after `LINEAGEIQ_IDLE_MINUTES` (default 45) without use,
and at most `LINEAGEIQ_MAX_USERS` (default 8) run at once; raise it if the app has the memory. Saved lineages live in Databricks as before,
so closing a copy loses nothing. There is no sign-in screen in the app: sign-in is Databricks' own. Running `uvicorn server:app` on a laptop
is unchanged and single-user.

**What is private and what is shared.** Saved lineages (the append-only tables `lineage_registry`, `lineage_versions`, `lineage_saved_*` and the
volume snapshots) are shared by everyone who uses the same storage schema, and each app copy re-reads them from Databricks before starting
or saving a lineage. If two people save at the same moment, the second save becomes the next version number instead of being lost.
Everything else is one user's private working copy: drafts, mappings, edits and the collected source metadata are stored in tables suffixed
with the user's id (for example `lineage_sessions__3fa9c2d41b7e0a55`), so two people never overwrite each other's draft. The optional AI/BI
dashboard views in `sql/ai_bi_views.sql` read the unsuffixed working tables and so show nothing in a shared deployment; build them on the
shared `lineage_saved_*` tables instead.

**Safety limits in a deployed app** (on a laptop none of these apply; they switch on when `DATABRICKS_APP_NAME` is set or `LINEAGEIQ_RESTRICTED=1`):
- The user's name is trusted only when the request comes through Databricks' proxy. A request without it gets HTTP 401, and a forged name has no
  effect anywhere else (set `LINEAGEIQ_TRUST_PROXY=1` only behind your own sign-in proxy).
- Metadata files (`TABLEAU_FILE`, `OTHER_METADATA_FILE`) are read only from the folder on the app's disk named by `LINEAGEIQ_FILES_DIR`, only `.csv` and `.json`, and
  nothing outside that folder (links included). Leave it unset to turn file import off.
- A connection cannot point at the app server itself, a link-local address (such as the cloud metadata service) or another reserved address.
  `LINEAGEIQ_ALLOWED_HOSTS` (comma-separated names or `.domain` suffixes) limits connections to the hosts you list.

**Things the platform decides, not the app.**
- *Network:* the app runs in Databricks' network. A source behind a firewall or on a private network (an on-premises Oracle, a Tableau or
  MicroStrategy server) must be reachable from there (allow-list, private link or a gateway). Cloud sources such as Power BI and Snowflake usually are.
- *Power BI:* inside a deployed app use a service principal (tenant ID, client ID, secret) in the connection. The personal device-code sign-in
  (`python -m lineageiq.pbi_login`) needs a terminal and is for local runs only. The tenant admin must allow service principals to use the APIs.
- *AI scoring:* `app.yaml` uses Databricks' own model (`mosaic`), which needs no key; the app's identity needs access to that serving endpoint.
  Groq, OpenAI or Gemini need their key and outbound internet access.
- *Speed:* a stopped SQL warehouse needs up to a minute to start; the app loads in the background and Unity Catalog metadata is read live
  at start, so a very large catalog takes longer. Limit it with the connection's schema setting (`UC_SCHEMAS`).
- *Other databases:* the drivers for PostgreSQL, MySQL, SQL Server, Snowflake and Redshift are in `requirements.txt`; add the driver of any other
  engine there. ODBC-based drivers (`pyodbc`) need system libraries a Databricks App does not have.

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

Checked against live systems: Databricks Unity Catalog, Oracle, and Power BI through the Fabric collector. Not yet run against
real services: Tableau, MicroStrategy, SQL databases other than Oracle (each needs its driver), the Power BI native and
extractor collectors, and the Marketplace packaging. The Purview and Collibra files follow the vendors' documented formats
but have not been imported into either product.


## What changed in 1.1

- **Settings is the first tab.** Set up the environment there (mode, Databricks, Oracle, Power BI, LLM, matching) with Save and Test connection per section; secrets are masked and kept in `.env`. Unset fields show the value actually in use.
- **Faster refresh.** Refresh runs as a background job with live progress (`POST /api/refresh`, poll `GET /api/refresh`). Metadata tables are read once and cached, only tables that changed are written back, Oracle and Power BI are collected side by side, one warehouse connection is reused, and LLM answers are cached in memory for the life of the app. The page opens at once; data loads in the background.
- **Databricks-style lineage graph is back** (Explorer, "Lineage graph"): table cards, column lists, transform nodes, hops, `+` to expand, dashed amber links for review. `GET /api/view/html` serves it as a standalone page. "Column trace" keeps the new React trace view.
- **Everything from the earlier dashboard is back:** status bar (mode, connection, catalog.schema, LLM, thresholds), last-run metrics, impact analysis counts, review cards with evidence plus the table of all stitched links, JSON, OpenLineage, PDF, Purview and Collibra export.
- **Nothing hard-wired.** Systems, colours, link methods, impact node types, graph defaults, setting choices and ranges live in `lineageiq/ui_config.json` (override with `LINEAGEIQ_UI_CONFIG`) and reach the UI through `GET /api/config`. Thresholds, catalogs, workers and sampling come from settings / environment.
