"""Tableau Cloud / Server: data sources, their fields and the Databricks tables and columns they read.

Uses the REST API to sign in with a personal access token, then the Metadata API (GraphQL), which reports for
every field the upstream database column it comes from. Published data sources and data sources embedded in
workbooks are both read. Read-only; nothing is changed in Tableau.

Needs: TABLEAU_SERVER (https://10ax.online.tableau.com or your server), TABLEAU_SITE (the site's content URL,
blank for the default site), TABLEAU_PAT_NAME and TABLEAU_PAT_SECRET. The Metadata API must be enabled
(it is on Tableau Cloud). Without access, export the same columns to a file (see bi_file.py) and set
TABLEAU_FILE instead.
"""

from __future__ import annotations

import re

import pandas as pd
import requests

from .bi_file import frames

SYSTEM = "Tableau"
API_VERSION = "3.19"
_FIELDS = """
  name
  fields {
    name
    ... on ColumnField { dataType upstreamColumns { name table { name ... on DatabaseTable { fullName schema database { name } } } } }
    ... on CalculatedField { dataType }
  }
"""
QUERY = """
query lineageiq($first: Int!, $after: String) {
  publishedDatasourcesConnection(first: $first, after: $after) {
    nodes { %s }
    pageInfo { hasNextPage endCursor }
  }
}
""" % _FIELDS
EMBEDDED = """
query lineageiq($first: Int!, $after: String) {
  workbooksConnection(first: $first, after: $after) {
    nodes { name embeddedDatasources { %s } }
    pageInfo { hasNextPage endCursor }
  }
}
""" % _FIELDS


def uc_name(table: dict) -> str:
    """Upstream database table -> catalog.schema.table as Unity Catalog names it (brackets and quotes dropped)."""
    clean = lambda s: (s or "").strip().strip("[]`\"").lower()  # noqa: E731
    full = (table or {}).get("fullName") or ""
    # [catalog].[schema].[table], `a`.`b`.`c` or a.b.c
    parts = [clean(next(x for x in m if x)) for m in re.findall(r"\[([^\]]+)\]|`([^`]+)`|\"([^\"]+)\"|([^.\[\]`\"]+)", full)]
    db = clean(((table or {}).get("database") or {}).get("name"))
    if not parts:
        parts = [clean((table or {}).get("schema")), clean((table or {}).get("name"))]
    if len(parts) < 3 and db:  # schema.table: the catalog is the connection's database
        parts = [db] + parts
    parts = [p for p in parts if p]
    return ".".join(parts[-3:])


def rows_from(container: str, ds: dict) -> list[dict]:
    """One row per field: grouped under the upstream table it reads (calculated fields: under the data source)."""
    out = []
    for f in ds.get("fields") or []:
        ups = [u for u in (f.get("upstreamColumns") or []) if u]
        up = ups[0] if ups else None
        table = (up or {}).get("table") or {}
        out.append({"container": container, "table_name": table.get("name") or ds.get("name") or container,
                    "column_name": f.get("name") or "", "data_type": (f.get("dataType") or "").lower(),
                    "source_table": uc_name(table) if up else "", "source_column": ((up or {}).get("name") or "").lower()})
    return out


class TableauCollector:
    def __init__(self, server: str, site: str, pat_name: str, pat_secret: str, timeout: int = 60) -> None:
        self.server, self.site = server.rstrip("/"), site
        self.pat_name, self.pat_secret, self.timeout = pat_name, pat_secret, timeout
        self.token = ""

    def sign_in(self) -> str:
        body = {"credentials": {"personalAccessTokenName": self.pat_name, "personalAccessTokenSecret": self.pat_secret,
                                "site": {"contentUrl": self.site}}}
        r = requests.post(f"{self.server}/api/{API_VERSION}/auth/signin", json=body,
                          headers={"Accept": "application/json"}, timeout=self.timeout)
        r.raise_for_status()
        cred = r.json()["credentials"]
        self.token = cred["token"]
        return cred.get("site", {}).get("contentUrl", self.site)

    def sign_out(self) -> None:
        if self.token:
            try:
                requests.post(f"{self.server}/api/{API_VERSION}/auth/signout", headers={"X-Tableau-Auth": self.token},
                              timeout=self.timeout)
            finally:
                self.token = ""

    def _pages(self, query: str, key: str):
        after = None
        while True:
            r = requests.post(f"{self.server}/api/metadata/graphql", json={"query": query, "variables": {"first": 50, "after": after}},
                              headers={"X-Tableau-Auth": self.token, "Accept": "application/json"}, timeout=self.timeout)
            r.raise_for_status()
            doc = r.json()
            if doc.get("errors"):
                raise RuntimeError("Tableau Metadata API: " + "; ".join(e.get("message", "") for e in doc["errors"]))
            conn = doc["data"][key]
            yield from conn["nodes"]
            if not conn["pageInfo"]["hasNextPage"]:
                return
            after = conn["pageInfo"]["endCursor"]

    def collect(self) -> dict[str, pd.DataFrame]:
        self.sign_in()
        try:
            rows = []
            for ds in self._pages(QUERY, "publishedDatasourcesConnection"):
                rows += rows_from(ds["name"], ds)
            for wb in self._pages(EMBEDDED, "workbooksConnection"):
                for ds in wb.get("embeddedDatasources") or []:
                    rows += rows_from(f"{wb['name']} / {ds.get('name') or 'data source'}", ds)
        finally:
            self.sign_out()
        return frames(SYSTEM, pd.DataFrame(rows))
