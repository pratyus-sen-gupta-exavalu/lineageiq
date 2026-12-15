"""Saved connections: one Databricks workspace + one Unity Catalog, plus the Oracle, Power BI, Tableau and other
systems around it. Each one is a KEY=VALUE file connections/<id>.env (git-ignored, like .env); the app-wide
settings (LLM, thresholds) stay in .env, which also names the active connection (ACTIVE_CONNECTION).

Activating a connection puts its values into the process environment, where Config reads them. Lineages are
stored in that connection's <catalog>.<schema>, so each connection has its own saved lineages.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from . import guard
from . import secrets_box as SB
from . import settings as ST

SECTIONS = ["databricks", "oracle", "sourcedb", "powerbi", "tableau", "other"]
KEYS = [k for s in SECTIONS for k in ST.SECTIONS[s]]
NAME = "CONNECTION_NAME"
ACTIVE = "ACTIVE_CONNECTION"


def folder() -> Path:
    return Path(os.environ.get("LINEAGEIQ_CONNECTIONS_DIR", ST.ENV_PATH.parent / "connections"))


def _path(cid: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", cid or ""):
        raise KeyError(cid)
    return folder() / f"{cid}.env"


def _read(path: Path) -> dict[str, str]:
    vals: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                k, v = k.strip(), v.strip()
                vals[k] = SB.unseal(v) if k in ST.SECRETS else v
    return vals


def _write(path: Path, vals: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "# LineageIQ connection (secrets: keep this file private)\n" + "".join(
        f"{k}={SB.seal(vals[k]) if k in ST.SECRETS else vals[k]}\n" for k in [NAME, *KEYS] if vals.get(k, "") != "")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)


def values(cid: str) -> dict[str, str]:
    p = _path(cid)
    if not p.exists():
        raise KeyError(cid)
    return _read(p)


def active_id() -> str:
    cid = ST.read_env().get(ACTIVE, "")
    try:
        return cid if cid and _path(cid).exists() else ""
    except KeyError:
        return ""


def _summary(cid: str, v: dict[str, str]) -> dict:
    return {"id": cid, "name": v.get(NAME) or cid, "host": v.get("DATABRICKS_HOST", ""),
            "catalog": v.get("LINEAGEIQ_CATALOG", ""), "schema": v.get("LINEAGEIQ_SCHEMA", "") or "lineage_metadata",
            "warehouse_id": v.get("DATABRICKS_WAREHOUSE_ID", ""),
            "systems": {"oracle": bool(v.get("ORACLE_DSN")), "sourcedb": bool(v.get("SRCDB_URL") or v.get("SRCDB_HOST")),
                        "powerbi": bool(v.get("PBI_CLIENT_ID") or v.get("PBI_WORKSPACES")),
                        "tableau": bool(v.get("TABLEAU_SERVER") and v.get("TABLEAU_PAT_NAME") or v.get("TABLEAU_FILE")),
                        "other": bool(v.get("OTHER_METADATA_FILE") or v.get("MSTR_URL"))}}


def list_all() -> list[dict]:
    act = active_id()
    out = []
    d = folder()
    for p in sorted(d.glob("*.env")) if d.exists() else []:
        out.append({**_summary(p.stem, _read(p)), "active": p.stem == act})
    return sorted(out, key=lambda c: c["name"].lower())


def masked(cid: str) -> dict:
    """A connection's settings per section; secrets come back as MASK when set."""
    v = values(cid)
    sections = {s: {k: (ST.MASK if v.get(k) else "") if k in ST.SECRETS else v.get(k, "") for k in ST.SECTIONS[s]}
                for s in SECTIONS}
    return {**_summary(cid, v), "active": cid == active_id(), "sections": sections}


def _clean(updates: dict[str, str], old: dict[str, str]) -> dict[str, str]:
    bad = set(updates) - set(KEYS) - {NAME}
    if bad:
        raise ValueError(f"Unknown setting(s): {', '.join(sorted(bad))}")
    out = dict(old)
    for k, val in updates.items():
        val = str(val).strip()
        if k in ST.SECRETS and val == ST.MASK:
            continue  # unchanged
        out[k] = ST.base_host(val) if k == "DATABRICKS_HOST" and val else val
    guard.check(out)  # a shared deployment refuses files and hosts only the server could reach
    return out


def _slug(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "connection"
    cid, n = base, 2
    while (folder() / f"{cid}.env").exists():
        cid, n = f"{base}-{n}", n + 1
    return cid


def create(name: str, updates: dict[str, str]) -> str:
    name = (name or "").strip()
    if not name:
        raise ValueError("Give the connection a name.")
    if any(c["name"].lower() == name.lower() for c in list_all()):
        raise ValueError(f"A connection named '{name}' exists already.")
    vals = _clean(updates, {})
    if not (vals.get("DATABRICKS_HOST") and vals.get("DATABRICKS_WAREHOUSE_ID") and vals.get("LINEAGEIQ_CATALOG")):
        raise ValueError("A connection needs the Databricks host, SQL warehouse and Unity Catalog.")
    vals[NAME] = name
    cid = _slug(name)
    _write(_path(cid), vals)
    return cid


def update(cid: str, updates: dict[str, str]) -> list[str]:
    old = values(cid)
    new = _clean(updates, old)
    _write(_path(cid), new)
    if cid == active_id():
        apply(cid)
    return sorted(k for k in new if new.get(k) != old.get(k))


def delete(cid: str) -> None:
    p = _path(cid)
    if not p.exists():
        raise KeyError(cid)
    p.unlink()
    if ST.read_env().get(ACTIVE) == cid:
        ST.write_env({ACTIVE: ""})
        clear()


def clear() -> None:
    for k in KEYS:
        os.environ.pop(k, None)


def apply(cid: str) -> None:
    """Put the connection's values into the environment (keys it does not set are cleared)."""
    v = values(cid)
    guard.check(v)
    for k in KEYS:
        if v.get(k):
            os.environ[k] = v[k]
        else:
            os.environ.pop(k, None)
    os.environ.pop("UC_CATALOGS", None)  # the lineage works in the connection's own catalog only


def activate(cid: str) -> None:
    apply(cid)
    ST.write_env({ACTIVE: cid})


def test(section: str, updates: dict[str, str], cid: str | None = None) -> dict:
    """Test one system of a saved connection (cid) or of a new one (unsaved values only)."""
    base = values(cid) if cid else {}
    return ST.test_connection(section, updates, base=base)


def schemas(updates: dict[str, str], cid: str | None = None) -> list[str]:
    """Schema names of the Unity Catalog of a saved connection (cid) or of unsaved form values."""
    return ST.list_schemas(updates, base=values(cid) if cid else {})


def migrate_env() -> str:
    """First start: the connection kept in .env becomes the saved connection 'default' (and the active one).
    Its keys are moved out of .env (a copy of the old file is kept as .env.before-connections)."""
    if list_all():
        cid = active_id()
        if cid:
            apply(cid)
        return ""
    env = ST.read_env()
    if not (env.get("DATABRICKS_HOST") and env.get("DATABRICKS_WAREHOUSE_ID")):
        return ""
    vals = {k: env[k] for k in KEYS if env.get(k)}
    vals.setdefault("LINEAGEIQ_CATALOG", env.get("LINEAGEIQ_CATALOG", "main"))
    host = re.sub(r"^https?://", "", vals.get("DATABRICKS_HOST", "")).split(".")[0]
    vals[NAME] = f"{vals['LINEAGEIQ_CATALOG']} · {host}" if host else vals["LINEAGEIQ_CATALOG"]
    _write(_path("default"), vals)
    if ST.ENV_PATH.exists():
        backup = ST.ENV_PATH.with_name(ST.ENV_PATH.name + ".before-connections")
        if not backup.exists():
            backup.write_text(ST.ENV_PATH.read_text(encoding="utf-8"), encoding="utf-8")
        text = ST.ENV_PATH.read_text(encoding="utf-8")
        for k in KEYS + ["UC_CATALOGS"]:
            text = re.sub(rf"^{re.escape(k)}\s*=.*\n?", "", text, flags=re.MULTILINE)
        ST.ENV_PATH.write_text(text, encoding="utf-8")
    activate("default")
    return "default"
