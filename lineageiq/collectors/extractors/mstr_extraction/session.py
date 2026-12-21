from mstrio.connection import Connection
import certifi

from .constants import _REQUEST_TIMEOUT


def get_connection(config: dict) -> Connection:
    return Connection(
        base_url=config["base_url"],
        username=config["username"],
        password=config["password"],
        project_id=config["project_id"],
        login_mode=config["login_mode"],
        certificate_path=certifi.where(),
        request_timeout=_REQUEST_TIMEOUT[1],
    )


def get_object_info(conn: Connection, obj_id: str, type_code: int, cache: dict) -> dict:
    key = (obj_id or "").upper()
    if key in cache:
        return cache[key]
    base = conn.base_url.rstrip("/")
    r = conn._session.get(f"{base}/api/objects/{obj_id}", params={"type": type_code}, timeout=_REQUEST_TIMEOUT)
    info = r.json() if r.status_code == 200 else {"__error__": f"HTTP {r.status_code}"}
    cache[key] = info
    return info


def get_project_tenant_id(conn: Connection) -> str | None:
    base = conn.base_url.rstrip("/")
    r = conn._session.get(f"{base}/api/projects", timeout=_REQUEST_TIMEOUT)
    if r.status_code != 200:
        return None
    for p in r.json():
        if p.get("id") == conn.project_id:
            return p.get("tenantId")
    return None


def resolve_dataset_project(conn: Connection, obj_info: dict, project_tenant_id: str | None) -> tuple[str, str]:
    if obj_info.get("__error__"):
        err = f"N/A — dataset object lookup failed ({obj_info['__error__']})"
        return err, err

    md_tenant_id = obj_info.get("mdTenantId")
    md_tenant_name = obj_info.get("mdTenantName")
    if not md_tenant_id and not md_tenant_name:
        marker = "N/A — shared/tenant-less object, no project field on this response"
        return marker, marker

    if project_tenant_id and md_tenant_id == project_tenant_id:
        return conn.project_id, f"{conn.project_name} (not observed in this environment: dataset stayed same-project as referencing dossier)"

    return (
        f"differs from referencing dossier's project (tenant: {md_tenant_name or md_tenant_id})",
        f"{md_tenant_name or md_tenant_id} (cross-project dataset — differs from the referencing dossier's own project {conn.project_name})",
    )
