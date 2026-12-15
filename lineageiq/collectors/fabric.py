"""Power BI collector that reads item definitions from the workspaces in PBI_WORKSPACES.

Unlike the native Scanner-API collector it needs no tenant-admin settings: it calls the Fabric
`getDefinition` APIs (semantic model as TMSL model.bim, report as PBIR), which only need Contributor
access to the workspace. It signs in with the service principal when PBI_CLIENT_ID is set, otherwise
with the user's own account cached by `python -m lineageiq.pbi_login` (device code, no secret).
"""

from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path

import pandas as pd

from ..config import Config
from .pbi_definitions import collect_definitions

FABRIC = "https://api.fabric.microsoft.com/v1"
SCOPE = "https://api.fabric.microsoft.com/.default"
PUBLIC_CLIENT = "04b07795-8ddb-461a-bbee-02f9e1bf7b46"  # Microsoft's Azure CLI public client (device-code sign-in)


def token_cache_path() -> Path:
    return Path(os.environ.get("PBI_TOKEN_CACHE") or Path.cwd() / ".pbi_token_cache.bin")


def user_app():
    import msal

    cache = msal.SerializableTokenCache()
    path = token_cache_path()
    if path.exists():
        cache.deserialize(path.read_text())
    app = msal.PublicClientApplication(PUBLIC_CLIENT, authority="https://login.microsoftonline.com/organizations",
                                       token_cache=cache)
    return app, cache, path


def user_token(scope: str = SCOPE) -> str:
    app, cache, path = user_app()
    accounts = app.get_accounts()
    res = app.acquire_token_silent([scope], account=accounts[0]) if accounts else None
    if cache.has_state_changed:
        path.write_text(cache.serialize())
    if not res or "access_token" not in res:
        if os.environ.get("DATABRICKS_APP_NAME"):  # a deployed app has no terminal for the device-code sign-in
            raise RuntimeError("Power BI needs a service principal in this connection (tenant ID, client ID and secret): "
                               "a personal sign-in cannot be done inside a deployed app.")
        raise RuntimeError("Power BI sign-in needed: run `python -m lineageiq.pbi_login`")
    return res["access_token"]


class FabricCollector:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    def _token(self) -> str:
        if self.cfg.pbi_client_id and self.cfg.pbi_client_secret:
            import msal

            app = msal.ConfidentialClientApplication(
                self.cfg.pbi_client_id, authority=f"https://login.microsoftonline.com/{self.cfg.pbi_tenant_id}",
                client_credential=self.cfg.pbi_client_secret)
            return app.acquire_token_for_client(scopes=[SCOPE])["access_token"]
        return user_token()

    def _get(self, url: str):
        import requests

        r = requests.get(url, headers=self.h, timeout=60)
        r.raise_for_status()
        return r.json()

    def _definition(self, url: str) -> list[dict]:
        import requests

        r = requests.post(url, headers=self.h, timeout=60)
        if r.status_code == 202:
            loc = r.headers["Location"]
            while True:
                time.sleep(int(r.headers.get("Retry-After", 2)))
                st = requests.get(loc, headers=self.h, timeout=60).json().get("status")
                if st == "Succeeded":
                    r = requests.get(loc + "/result", headers=self.h, timeout=120)
                    break
                if st in ("Failed", "Cancelled"):
                    return []
        r.raise_for_status()
        return r.json().get("definition", {}).get("parts", [])

    def collect(self) -> dict[str, pd.DataFrame]:
        self.h = {"Authorization": f"Bearer {self._token()}"}
        frames: list[dict[str, pd.DataFrame]] = []
        for ws in self.cfg.pbi_workspaces:
            name = self._get(f"{FABRIC}/workspaces/{ws}").get("displayName", ws)
            models = []
            for sm in self._get(f"{FABRIC}/workspaces/{ws}/semanticModels")["value"]:
                parts = self._definition(f"{FABRIC}/workspaces/{ws}/semanticModels/{sm['id']}/getDefinition?format=TMSL")
                bim = next((p for p in parts if p["path"] == "model.bim"), None)
                if bim:
                    models.append((sm["id"], sm["displayName"], json.loads(base64.b64decode(bim["payload"]))["model"]))
            reports = []
            for rp in self._get(f"{FABRIC}/workspaces/{ws}/reports")["value"]:
                parts = self._definition(f"{FABRIC}/workspaces/{ws}/reports/{rp['id']}/getDefinition?format=PBIR")
                reports.append((rp["id"], rp["displayName"], self._dataset_of(parts), parts))
            frames.append(collect_definitions(models, reports, ws, name))
        if not frames:
            return {}
        return {k: pd.concat([f[k] for f in frames], ignore_index=True) for k in frames[0]}

    @staticmethod
    def _dataset_of(parts: list[dict]) -> str | None:
        pbir = next((p for p in parts if p["path"] == "definition.pbir"), None)
        if not pbir:
            return None
        conn = json.loads(base64.b64decode(pbir["payload"])).get("datasetReference", {}).get("byConnection") or {}
        cs = conn.get("connectionString") or ""
        for piece in cs.split(";"):
            k, _, v = piece.partition("=")
            if k.strip().lower() == "semanticmodelid":
                return v.strip()
        return conn.get("pbiModelDatabaseName")
