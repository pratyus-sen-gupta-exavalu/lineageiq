from mstrio.connection import Connection

from .constants import _REQUEST_TIMEOUT


def get_project_datasources(conn: Connection, project_id: str) -> list[dict]:
    base = conn.base_url.rstrip("/")
    r = conn._session.get(
        f"{base}/api/projects/{project_id}/datasources",
        timeout=_REQUEST_TIMEOUT,
    )
    if r.status_code != 200:
        return []
    out = []
    for ds in r.json().get("datasources", []) or []:
        database = ds.get("database") or {}
        connection = database.get("connection") or {}
        dbms = ds.get("dbms") or {}
        out.append({
            "object_id": ds.get("id"),
            "object_name": ds.get("name"),
            "db_type": database.get("type"),
            "db_version": database.get("version"),
            "dbms_name": dbms.get("name"),
            "connection_id": connection.get("id"),
            "connection_name": connection.get("name"),
        })
    return out


def get_project_hierarchies(conn: Connection, project_id: str) -> list[dict]:
    base = conn.base_url.rstrip("/")
    r = conn._session.get(
        f"{base}/api/model/hierarchies",
        headers={"X-MSTR-ProjectID": project_id},
        timeout=_REQUEST_TIMEOUT,
    )
    if r.status_code != 200:
        return []
    return [
        {"object_id": h.get("objectId"), "object_name": h.get("name")}
        for h in r.json().get("hierarchies", []) or []
    ]
