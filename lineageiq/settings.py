"""Settings kept in the project's .env file: read (secrets masked), update, and test connections.

Shared by the web API; the values are the same env vars Config reads.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from . import guard
from . import secrets_box as SB

ENV_PATH = Path(os.environ.get("LINEAGEIQ_ENV_FILE", Path(__file__).resolve().parent.parent / ".env"))

# section -> keys the UI may read and write; secrets are never returned in clear
SECTIONS: dict[str, list[str]] = {
    "llm": ["LLM_PROVIDER", "LLM_MODEL", "GROQ_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"],
    "databricks": ["DATABRICKS_HOST", "DATABRICKS_TOKEN", "DATABRICKS_WAREHOUSE_ID", "LINEAGEIQ_CATALOG", "UC_SCHEMAS"],
    "oracle": ["ORACLE_DSN", "ORACLE_USER", "ORACLE_PASSWORD", "ORACLE_SCHEMAS"],
    "sourcedb": ["SRCDB_ENGINE", "SRCDB_HOST", "SRCDB_PORT", "SRCDB_DATABASE", "SRCDB_USER", "SRCDB_PASSWORD", "SRCDB_SCHEMAS", "SRCDB_URL"],
    "powerbi": ["PBI_TENANT_ID", "PBI_CLIENT_ID", "PBI_CLIENT_SECRET", "PBI_WORKSPACES", "PBI_COLLECTOR"],
    "tableau": ["TABLEAU_SERVER", "TABLEAU_SITE", "TABLEAU_PAT_NAME", "TABLEAU_PAT_SECRET", "TABLEAU_FILE"],
    "other": ["OTHER_SYSTEM_NAME", "OTHER_COLLECTOR", "OTHER_METADATA_FILE", "MSTR_URL", "MSTR_USER", "MSTR_PASSWORD", "MSTR_PROJECT_ID", "MSTR_LOGIN_MODE"],
    "matching": ["AUTO_THRESHOLD", "REVIEW_THRESHOLD", "SAMPLE_MATCHING", "SAMPLE_ROWS", "SAMPLE_EXCLUDE"],
}
SECRETS = {"GROQ_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "DATABRICKS_TOKEN", "ORACLE_PASSWORD", "PBI_CLIENT_SECRET",
           "TABLEAU_PAT_SECRET", "SRCDB_PASSWORD", "SRCDB_URL", "MSTR_PASSWORD"}
ALLOWED = {k for keys in SECTIONS.values() for k in keys}
MASK = "••••••••"

LLM_MODEL_DEFAULTS = {"groq": "qwen/qwen3.8-27b", "openai": "gpt-4o-mini", "gemini": "gemini-2.0-flash",
                      "mosaic": "databricks-meta-llama-3-3-70b-instruct", "heuristic": ""}
LLM_KEY_NAMES = {"groq": "GROQ_API_KEY", "openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY"}
LLM_BASE_URLS = {"groq": "https://api.groq.com/openai/v1",
                 "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/"}


def read_env() -> dict[str, str]:
    vals: dict[str, str] = {}
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                k, v = k.strip(), v.strip()
                vals[k] = SB.unseal(v) if k in SECRETS else v
    return vals


def write_env(updates: dict[str, str]) -> None:
    text = ENV_PATH.read_text(encoding="utf-8") if ENV_PATH.exists() else ""
    for key, val in updates.items():
        stored = SB.seal(val) if key in SECRETS else val  # secrets are encrypted in the file, plain in the process
        pattern = re.compile(rf"^({re.escape(key)}\s*=).*$", re.MULTILINE)
        if pattern.search(text):
            text = pattern.sub(lambda m, v=stored: m.group(1) + v, text)
        else:
            text += ("" if text.endswith("\n") or not text else "\n") + f"{key}={stored}\n"
        os.environ[key] = val
    ENV_PATH.write_text(text, encoding="utf-8")


def value(key: str, default: str = "") -> str:
    return read_env().get(key, os.environ.get(key, default))


def get_settings() -> dict[str, dict[str, str]]:
    """Current values per section. Secrets come back as MASK when set, '' when not."""
    out = {}
    for section, keys in SECTIONS.items():
        out[section] = {k: (MASK if value(k) else "") if k in SECRETS else value(k) for k in keys}
    return out


def base_host(host: str) -> str:
    m = re.match(r"(https?://[^/?#]+)", host.strip())
    return m.group(1) if m else host.strip()


def update_settings(updates: dict[str, str]) -> list[str]:
    """Write allowed keys. A secret sent back as MASK means 'unchanged'. Returns the keys written."""
    bad = set(updates) - ALLOWED
    if bad:
        raise ValueError(f"Unknown setting(s): {', '.join(sorted(bad))}")
    clean = {k: str(v).strip() for k, v in updates.items() if not (k in SECRETS and v == MASK)}
    if "DATABRICKS_HOST" in clean:
        clean["DATABRICKS_HOST"] = base_host(clean["DATABRICKS_HOST"])
    write_env(clean)
    return sorted(clean)


def _merged(section: str, overrides: dict[str, str], base: dict[str, str] | None = None) -> dict[str, str]:
    """Saved values for a section (from `base`, e.g. a saved connection, else the active settings), overridden
    by unsaved form values (MASK = keep the saved secret)."""
    vals = {k: (base.get(k, "") if base is not None else value(k)) for k in SECTIONS[section]}
    vals.update({k: v for k, v in overrides.items() if k in vals and v != MASK})
    return vals


def list_schemas(overrides: dict[str, str] | None = None, base: dict[str, str] | None = None) -> list[str]:
    """The schemas of the connection's Unity Catalog, by name, for the schema picker (system schemas and the app's own
    storage schema are left out)."""
    from databricks import sql as dbsql

    v = _merged("databricks", overrides or {}, base)
    guard.check(v)
    cat = v.get("LINEAGEIQ_CATALOG", "")
    if not (v["DATABRICKS_HOST"] and v["DATABRICKS_TOKEN"] and v["DATABRICKS_WAREHOUSE_ID"] and cat):
        raise ValueError("Enter the workspace URL, token, SQL warehouse ID and Unity Catalog first.")
    own = os.environ.get("LINEAGEIQ_SCHEMA", "") or "lineage_metadata"
    with dbsql.connect(server_hostname=base_host(v["DATABRICKS_HOST"]).replace("https://", ""),
                       http_path=f"/sql/1.0/warehouses/{v['DATABRICKS_WAREHOUSE_ID']}", access_token=v["DATABRICKS_TOKEN"]) as conn, conn.cursor() as cur:
        cur.execute(f"SELECT schema_name FROM `{cat}`.information_schema.schemata ORDER BY schema_name")
        names = [r[0] for r in cur.fetchall()]
    return [n for n in names if n.lower() not in ("information_schema", "default", own.lower())]


def test_connection(section: str, overrides: dict[str, str] | None = None, base: dict[str, str] | None = None) -> dict:
    """Try a connection with saved values plus any unsaved form values. Returns {ok, message}."""
    v = _merged(section, overrides or {}, base)
    try:
        guard.check(v)
        if section == "llm":
            prov = v["LLM_PROVIDER"] or "groq"
            model = v["LLM_MODEL"] or LLM_MODEL_DEFAULTS.get(prov, "")
            from .llm import OpenAICompatClient

            if prov in LLM_KEY_NAMES:
                key = v[LLM_KEY_NAMES[prov]]
                if not key:
                    return {"ok": False, "message": f"Enter the {prov} API key first."}
                from openai import OpenAI

                kw = {"base_url": LLM_BASE_URLS[prov]} if prov in LLM_BASE_URLS else {}
                res = OpenAICompatClient(OpenAI(api_key=key, **kw), model, prov).complete_json(
                    "Reply with JSON only.", 'Return {"status":"ok"}')
                return {"ok": bool(res.get("status")), "message": f"Connected: {prov} / {model}"}
            if prov == "mosaic":
                from databricks.sdk import WorkspaceClient

                client = WorkspaceClient().serving_endpoints.get_open_ai_client()
                OpenAICompatClient(client, model, "mosaic").complete_json("Reply with JSON only.", 'Return {"status":"ok"}')
                return {"ok": True, "message": f"Connected: mosaic / {model}"}
            return {"ok": True, "message": "Offline heuristic: nothing to connect to."}
        if section == "databricks":
            from databricks import sql as dbsql
            from databricks.sdk import WorkspaceClient

            host, token, wh = base_host(v["DATABRICKS_HOST"]), v["DATABRICKS_TOKEN"], v["DATABRICKS_WAREHOUSE_ID"]
            cat = v.get("LINEAGEIQ_CATALOG", "")

            def sql_check():
                with dbsql.connect(server_hostname=host.replace("https://", ""), http_path=f"/sql/1.0/warehouses/{wh}",
                                   access_token=token) as conn, conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    if cat:  # the lineage works inside this one Unity Catalog: it must be readable
                        cur.execute(f"SELECT count(*) FROM `{cat}`.information_schema.tables")

            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(2) as ex:  # sign-in and warehouse check run side by side
                who = ex.submit(lambda: WorkspaceClient(host=host, token=token).current_user.me())
                sql_done = ex.submit(sql_check)
                me = who.result()
                sql_done.result()
            return {"ok": True, "message": f"Signed in as {me.user_name}; SQL warehouse {wh} ran a query"
                    + (f"; catalog '{cat}' is readable." if cat else ".")}
        if section == "sourcedb":
            from .collectors.sqlsource import test as test_sqlsource

            return {"ok": True, "message": test_sqlsource(v)}
        if section == "oracle":
            import oracledb

            with oracledb.connect(user=v["ORACLE_USER"], password=v["ORACLE_PASSWORD"], dsn=v["ORACLE_DSN"]) as conn:
                return {"ok": True, "message": f"Connected: Oracle {conn.version}"}
        if section == "powerbi" and not v.get("PBI_CLIENT_ID"):
            import requests

            from .collectors.fabric import FABRIC, user_token

            h = {"Authorization": f"Bearer {user_token()}"}
            names = []
            for ws in [w for w in v.get("PBI_WORKSPACES", "").split(",") if w]:
                r = requests.get(f"{FABRIC}/workspaces/{ws}", headers=h, timeout=30)
                r.raise_for_status()
                names.append(r.json().get("displayName", ws))
            return {"ok": True, "message": "Signed in with your account" + (f"; workspaces: {', '.join(names)}" if names else "; no PBI_WORKSPACES set.")}
        if section == "powerbi":
            import msal

            res = msal.ConfidentialClientApplication(
                v["PBI_CLIENT_ID"], authority=f"https://login.microsoftonline.com/{v['PBI_TENANT_ID']}",
                client_credential=v["PBI_CLIENT_SECRET"],
            ).acquire_token_for_client(scopes=["https://analysis.windows.net/powerbi/.default"])
            ok = "access_token" in res
            return {"ok": ok, "message": "Token acquired." if ok else str(res.get("error_description", res))}
        if section == "tableau" and not v.get("TABLEAU_PAT_NAME") and v.get("TABLEAU_FILE"):
            from .collectors.bi_file import BIFileCollector

            n = len(BIFileCollector("Tableau", v["TABLEAU_FILE"]).collect()["bi_tables"])
            return {"ok": n > 0, "message": f"{n} Tableau table(s) found in the file."}
        if section == "tableau":
            from .collectors.tableau import TableauCollector

            if not (v.get("TABLEAU_SERVER") and v.get("TABLEAU_PAT_NAME") and v.get("TABLEAU_PAT_SECRET")):
                return {"ok": False, "message": "Enter the server URL, token name and token secret (or a metadata file)."}
            tc = TableauCollector(v["TABLEAU_SERVER"], v.get("TABLEAU_SITE", ""), v["TABLEAU_PAT_NAME"], v["TABLEAU_PAT_SECRET"])
            site = tc.sign_in()
            tc.sign_out()
            return {"ok": True, "message": f"Signed in to Tableau site '{site or 'Default'}'."}
        if section == "other" and v.get("OTHER_COLLECTOR") == "microstrategy":
            from .collectors.microstrategy import list_projects

            name = v.get("OTHER_SYSTEM_NAME") or "MicroStrategy"
            if not (v.get("MSTR_URL") and v.get("MSTR_USER") and v.get("MSTR_PASSWORD")):
                return {"ok": False, "message": "Enter the MicroStrategy URL, user and password."}
            projects = list_projects(v["MSTR_URL"], v["MSTR_USER"], v["MSTR_PASSWORD"], v.get("MSTR_LOGIN_MODE") or "1")
            pid = v.get("MSTR_PROJECT_ID", "")
            if pid and pid not in {p["id"] for p in projects} and pid not in {p["name"] for p in projects}:
                return {"ok": False, "message": f"Signed in, but project '{pid}' was not found. Projects: " + ", ".join(p["name"] for p in projects)}
            return {"ok": True, "message": f"{name}: signed in; {len(projects)} project(s): " + ", ".join(p["name"] for p in projects[:8])}
        if section == "other":
            from .collectors.bi_file import BIFileCollector

            name = v.get("OTHER_SYSTEM_NAME") or "Other"
            if not v.get("OTHER_METADATA_FILE"):
                return {"ok": False, "message": "Enter the path of the metadata file (CSV or JSON)."}
            got = BIFileCollector(name, v["OTHER_METADATA_FILE"]).collect()
            return {"ok": len(got["bi_columns"]) > 0,
                    "message": f"{name}: {len(got['bi_tables'])} table(s), {len(got['bi_columns'])} column(s) in the file."}
        return {"ok": False, "message": f"Nothing to test for '{section}'."}
    except Exception as e:  # surface the real reason to the UI
        return {"ok": False, "message": str(e)}
