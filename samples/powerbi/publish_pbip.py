"""Publish samples/powerbi/SalesDemo (PBIP) to a Power BI workspace via the Fabric item-definition API,
bind the Databricks credential (DATABRICKS_TOKEN from .env) and refresh.

    python -m lineageiq.pbi_login                     # once: sign in with your own account
    python samples/powerbi/publish_pbip.py <workspace_id> [<project name> [<project folder>]]

Creates or updates the semantic model and report named after the project (default SalesDemo). Needs Contributor on the workspace."""
import base64, json, os, sys, time
from pathlib import Path
import requests
from dotenv import dotenv_values

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root))
os.environ.setdefault("PBI_TOKEN_CACHE", str(root / ".pbi_token_cache.bin"))
from lineageiq.collectors.fabric import user_token  # noqa: E402

FABRIC, PBI = "https://api.fabric.microsoft.com/.default", "https://analysis.windows.net/powerbi/api/.default"
token = user_token
WS = sys.argv[1]
env = dotenv_values(root / ".env")
NAME = sys.argv[2] if len(sys.argv) > 2 else "SalesDemo"
proj = Path(sys.argv[3]) if len(sys.argv) > 3 else root / "samples" / "powerbi" / NAME
F = "https://api.fabric.microsoft.com/v1"
P = "https://api.powerbi.com/v1.0/myorg"
fh = {"Authorization": f"Bearer {token(FABRIC)}"}
ph = {"Authorization": f"Bearer {token(PBI)}"}


def b64(b): return base64.b64encode(b).decode()


def parts(folder: Path, override: dict | None = None):
    out = []
    for f in sorted(folder.rglob("*")):
        rel = f.relative_to(folder).as_posix()
        if f.is_file() and rel != ".platform":
            data = (override or {}).get(rel) or f.read_bytes()
            out.append({"path": rel, "payload": b64(data), "payloadType": "InlineBase64"})
    return out


def lro(r):
    if r.status_code in (200, 201):
        return r.json() if r.content else {}
    if r.status_code != 202:
        raise SystemExit(f"{r.status_code} {r.text}")
    loc = r.headers["Location"]
    while True:
        time.sleep(int(r.headers.get("Retry-After", 3)))
        s = requests.get(loc, headers=fh)
        st = s.json().get("status")
        if st == "Succeeded":
            res = requests.get(loc + "/result", headers=fh)
            return res.json() if res.ok and res.content else {}
        if st in ("Failed", "Cancelled"):
            raise SystemExit(f"operation {st}: {s.text}")


def upsert(kind, name, defn):
    items = requests.get(f"{F}/workspaces/{WS}/{kind}", headers=fh)
    items.raise_for_status()
    found = next((i for i in items.json()["value"] if i["displayName"] == name), None)
    if found:
        lro(requests.post(f"{F}/workspaces/{WS}/{kind}/{found['id']}/updateDefinition", headers=fh, json={"definition": defn}))
        print(f"updated {kind} {name} {found['id']}")
        return found["id"]
    res = lro(requests.post(f"{F}/workspaces/{WS}/{kind}", headers=fh, json={"displayName": name, "definition": defn}))
    iid = res.get("id") or next(i["id"] for i in requests.get(f"{F}/workspaces/{WS}/{kind}", headers=fh).json()["value"]
                                 if i["displayName"] == name)
    print(f"created {kind} {name} {iid}")
    return iid


# 1. semantic model
model_id = upsert("semanticModels", NAME, {"parts": parts(proj / f"{NAME}.SemanticModel")})

# 2. report bound to it by connection
pbir = {"$schema": "https://developer.microsoft.com/json-schemas/fabric/item/report/definitionProperties/2.0.0/schema.json",
        "version": "4.0",
        "datasetReference": {"byConnection": {"connectionString":
            f'Data Source="powerbi://api.powerbi.com/v1.0/myorg/{WS}";initial catalog={NAME};'
            f"access mode=readonly;integrated security=ClaimsToken;semanticmodelid={model_id}"}}}
report_id = upsert("reports", NAME, {"parts": parts(proj / f"{NAME}.Report",
                                                           {"definition.pbir": json.dumps(pbir, indent=2).encode()})})

# 3. Databricks credential (PAT) on the model's data source
ds = requests.get(f"{P}/groups/{WS}/datasets/{model_id}/datasources", headers=ph)
ds.raise_for_status()
for d in ds.json()["value"]:
    print("datasource", d.get("datasourceType"), d.get("connectionDetails"))
    body = {"credentialDetails": {
        "credentialType": "Key",
        "credentials": json.dumps({"credentialData": [{"name": "key", "value": env["DATABRICKS_TOKEN"]}]}),
        "encryptedConnection": "Encrypted", "encryptionAlgorithm": "None", "privacyLevel": "Organizational"}}
    r = requests.patch(f"{P}/gateways/{d['gatewayId']}/datasources/{d['datasourceId']}", headers=ph, json=body)
    print("credential", r.status_code, r.text[:300])

# 4. refresh and wait
r = requests.post(f"{P}/groups/{WS}/datasets/{model_id}/refreshes", headers=ph, json={"notifyOption": "NoNotification"})
print("refresh requested", r.status_code, r.text[:300])
for _ in range(60):
    time.sleep(10)
    h = requests.get(f"{P}/groups/{WS}/datasets/{model_id}/refreshes?$top=1", headers=ph).json()["value"][0]
    if h["status"] != "Unknown":
        print("refresh", h["status"], json.dumps(h.get("serviceExceptionJson") or "")[:600])
        break
print(f"MODEL={model_id}\nREPORT={report_id}")
print(f"https://app.powerbi.com/groups/{WS}/reports/{report_id}")
