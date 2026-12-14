"""Power BI collector: Scanner API (workspaces, datasets, tables, columns, measures, sources)
plus report definitions (visual -> field usage) from the Fabric REST API.

This is the part Source IQ already does for MicroStrategy/Tableau-style metadata. If Source IQ has a
Power BI extractor, wrap it in a class with `collect()` returning the same pbi_* tables and use it
instead of `PowerBICollector`; nothing else in the pipeline changes.

The parse_* functions are pure and unit-tested. The HTTP calls follow the documented APIs but need
a tenant with service-principal access to admin APIs enabled before they can be exercised.
"""

from __future__ import annotations

import base64
import json
import re
import time

import pandas as pd

from ..config import Config

PBI = "https://api.powerbi.com/v1.0/myorg"
FABRIC = "https://api.fabric.microsoft.com/v1"

_M_NAMES = re.compile(r'\[Name\s*=\s*"([^"]+)"\s*,\s*Kind\s*=\s*"(Database|Schema|Table)"\s*\]', re.I)
_SQL_FROM = re.compile(r"\bfrom\s+`?([\w-]+)`?\.`?([\w-]+)`?\.`?([\w-]+)`?", re.I)


def parse_source_table(m_expression: str | None) -> str | None:
    """Extract 'catalog.schema.table' from a Databricks Power Query (M) expression."""
    if not m_expression:
        return None
    names = {kind.lower(): name for name, kind in _M_NAMES.findall(m_expression)}
    if {"database", "schema", "table"} <= names.keys():
        return f"{names['database']}.{names['schema']}.{names['table']}".lower()
    m = _SQL_FROM.search(m_expression)
    return ".".join(m.groups()).lower() if m else None


def parse_scan_result(scan: dict) -> dict[str, pd.DataFrame]:
    ws_rows, ds_rows, rep_rows, tbl_rows, col_rows = [], [], [], [], []
    for ws in scan.get("workspaces", []):
        for ds in ws.get("datasets", []):
            ds_rows.append((ds["id"], ds.get("name"), ws["id"]))
            for t in ds.get("tables", []):
                src = None
                for s in t.get("source", []) or []:
                    src = parse_source_table(s.get("expression")) or src
                tbl_rows.append((ds["id"], t["name"], src))
                for c in t.get("columns", []) or []:
                    col_rows.append((ds["id"], t["name"], c["name"], c.get("dataType"),
                                     None, c.get("expression"), "false"))
                for m in t.get("measures", []) or []:
                    col_rows.append((ds["id"], t["name"], m["name"], None, None, m.get("expression"), "true"))
        for r in ws.get("reports", []):
            rep_rows.append((ws["id"], ws.get("name"), r["id"], r.get("name"), r.get("datasetId")))
    from ..schema import TABLES

    return {
        "pbi_dataset": pd.DataFrame(ds_rows, columns=TABLES["pbi_dataset"]),
        "pbi_reports": pd.DataFrame(rep_rows, columns=TABLES["pbi_reports"]),
        "pbi_tables": pd.DataFrame(tbl_rows, columns=TABLES["pbi_tables"]),
        "pbi_columns": pd.DataFrame(col_rows, columns=TABLES["pbi_columns"]),
    }


def parse_pbir_parts(report_id: str, parts: list[dict]) -> list[tuple]:
    """Visual -> field usage rows from a PBIR report definition (list of {path, payload(base64)})."""
    pages: dict[str, str] = {}
    visuals: list[tuple[str, dict]] = []
    for p in parts:
        path = p.get("path", "")
        try:
            doc = json.loads(base64.b64decode(p["payload"]))
        except Exception:
            continue
        m = re.match(r"definition/pages/([^/]+)/page\.json$", path)
        if m:
            pages[m.group(1)] = doc.get("displayName", m.group(1))
        m = re.match(r"definition/pages/([^/]+)/visuals/([^/]+)/visual\.json$", path)
        if m:
            visuals.append((f"{m.group(1)}/{m.group(2)}", doc))
    rows = []
    for key, doc in visuals:
        page_id, visual_id = key.split("/")
        title = (
            doc.get("visual", {}).get("visualContainerObjects", {}).get("title", [{}])[0]
            .get("properties", {}).get("text", {}).get("expr", {}).get("Literal", {}).get("Value", "")
        ).strip("'") or doc.get("visual", {}).get("visualType", visual_id)
        for fields in (doc.get("visual", {}).get("query", {}).get("queryState", {}) or {}).values():
            for proj in fields.get("projections", []):
                f = proj.get("field", {})
                ref = f.get("Column") or f.get("Measure") or f.get("Aggregation", {}).get("Expression", {}).get("Column")
                if ref:
                    ent = ref.get("Expression", {}).get("SourceRef", {}).get("Entity")
                    if ent and ref.get("Property"):
                        rows.append((report_id, pages.get(page_id, page_id), visual_id, title, ent, ref["Property"]))
    return rows


class PowerBICollector:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    def _token(self, scope: str) -> str:
        import msal

        app = msal.ConfidentialClientApplication(
            self.cfg.pbi_client_id, authority=f"https://login.microsoftonline.com/{self.cfg.pbi_tenant_id}",
            client_credential=self.cfg.pbi_client_secret,
        )
        return app.acquire_token_for_client(scopes=[scope])["access_token"]

    def _scan(self) -> dict:
        import requests

        h = {"Authorization": f"Bearer {self._token('https://analysis.windows.net/powerbi/.default')}"}
        ids = [w["id"] for w in requests.get(f"{PBI}/admin/workspaces/modified?excludePersonalWorkspaces=true", headers=h, timeout=60).json()]
        result = {"workspaces": []}
        for i in range(0, len(ids), 100):  # API limit: 100 workspaces per scan
            r = requests.post(
                f"{PBI}/admin/workspaces/getInfo?datasetSchema=True&datasetExpressions=True&lineage=True&datasourceDetails=True",
                headers=h, json={"workspaces": ids[i : i + 100]}, timeout=60)
            scan_id = r.json()["id"]
            while requests.get(f"{PBI}/admin/workspaces/scanStatus/{scan_id}", headers=h, timeout=60).json()["status"] != "Succeeded":
                time.sleep(5)
            result["workspaces"] += requests.get(f"{PBI}/admin/workspaces/scanResult/{scan_id}", headers=h, timeout=120).json()["workspaces"]
        return result

    def _visuals(self, reports: pd.DataFrame) -> pd.DataFrame:
        import requests

        h = {"Authorization": f"Bearer {self._token('https://api.fabric.microsoft.com/.default')}"}
        rows: list[tuple] = []
        for r in reports.itertuples():
            resp = requests.post(f"{FABRIC}/workspaces/{r.workspace_id}/reports/{r.report_id}/getDefinition?format=PBIR", headers=h, timeout=60)
            if resp.status_code == 202:  # long-running operation
                loc = resp.headers["Location"]
                while True:
                    time.sleep(int(resp.headers.get("Retry-After", 3)))
                    st = requests.get(loc, headers=h, timeout=60).json()
                    if st.get("status") == "Succeeded":
                        resp = requests.get(loc + "/result", headers=h, timeout=120)
                        break
                    if st.get("status") == "Failed":
                        break
            if resp.ok:
                rows += parse_pbir_parts(r.report_id, resp.json().get("definition", {}).get("parts", []))
        from ..schema import TABLES

        return pd.DataFrame(rows, columns=TABLES["pbi_visual_columns"])

    def collect(self) -> dict[str, pd.DataFrame]:
        out = parse_scan_result(self._scan())
        out["pbi_visual_columns"] = self._visuals(out["pbi_reports"])
        return out
