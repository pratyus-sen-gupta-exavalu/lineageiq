"""
Project discovery — lets the connection form list a MicroStrategy
environment's actual projects (id + name) from base_url/username/password/
login_mode alone, before project_id is known, so the person creating a
connection can pick from a dropdown instead of typing a project GUID by
hand.

Deliberately synchronous/mstrio-based, same as mstr_extractor.py — callers
run it via asyncio.to_thread. Not a background task like extraction: this
runs during the request itself (POST /connections/discover-projects), so
the caller gets a real list or a real error back directly, not a report
row to poll.
"""
import certifi
from mstrio.connection import Connection
from mstrio.server import Environment


def discover_projects(config: dict) -> list[dict]:
    """
    Opens a project-less Connection (mstrio only needs base_url/username/
    password/login_mode to authenticate — project_id is optional, per
    mstrio.connection.Connection's own signature) and lists every project
    visible to that user. Raises whatever mstrio raises on auth/network
    failure — same convention as mstr_extractor.get_connection callers:
    the caller catches it and surfaces str(exc) as the real error message
    (e.g. "(Login failure); code: 'ERR003', ...") rather than a generic
    one.
    """
    conn = Connection(
        base_url=config["base_url"],
        username=config["username"],
        password=config["password"],
        login_mode=config["login_mode"],
        certificate_path=certifi.where(),
    )
    try:
        projects = Environment(conn).list_projects()
        return [{"id": p.id, "name": p.name} for p in projects]
    finally:
        conn.close()
