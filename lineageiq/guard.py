"""Limits that apply in a shared deployment (a Databricks App), where the server is not the user's own machine.

On a laptop nothing here applies. In a deployed app (DATABRICKS_APP_NAME set, or LINEAGEIQ_RESTRICTED=1) a user who types
connection settings must not be able to make the server read its own files or call addresses only the server can reach:

  * metadata files (TABLEAU_FILE, OTHER_METADATA_FILE) are read only from the folder LINEAGEIQ_FILES_DIR (CSV or JSON,
    symbolic links that leave it are refused). Without that folder the file option is off.
  * source hosts (Oracle, SQL database, Tableau, MicroStrategy, Databricks) must not be the server itself, a link-local
    address (the cloud metadata service) or another address that is never a data source. LINEAGEIQ_ALLOWED_HOSTS
    (comma-separated names or ".domain" suffixes) narrows it further to the hosts you list.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
from pathlib import Path
from urllib.parse import urlsplit

FILE_KEYS = ("TABLEAU_FILE", "OTHER_METADATA_FILE")
URL_KEYS = ("DATABRICKS_HOST", "TABLEAU_SERVER", "MSTR_URL", "SRCDB_URL")
FILE_TYPES = {".csv", ".json"}


def restricted() -> bool:
    return os.environ.get("LINEAGEIQ_RESTRICTED") == "1" or bool(os.environ.get("DATABRICKS_APP_NAME"))


def _host_of_url(value: str) -> str:
    return (urlsplit(value if "//" in value else f"//{value}").hostname or "").strip()


def _host_of_dsn(dsn: str) -> str:
    m = re.search(r"\bhost\s*=\s*([^)\s]+)", dsn, re.I)  # a full TNS descriptor
    if m:
        return m.group(1)
    return re.split(r"[:/]", dsn.strip().lstrip("/"), maxsplit=1)[0]


def _bad_address(ip: str) -> bool:
    a = ipaddress.ip_address(ip.split("%")[0])
    return a.is_loopback or a.is_link_local or a.is_unspecified or a.is_multicast or a.is_reserved


def _check_host(host: str, key: str) -> None:
    if not host:
        return
    allowed = [h.strip().lower() for h in os.environ.get("LINEAGEIQ_ALLOWED_HOSTS", "").split(",") if h.strip()]
    if allowed and not any(host.lower() == h or (h.startswith(".") and host.lower().endswith(h)) for h in allowed):
        raise ValueError(f"{key}: '{host}' is not one of the hosts this app may connect to.")
    try:
        addresses = {i[4][0] for i in socket.getaddrinfo(host, None)}
    except OSError:
        return  # does not resolve from here; the connection itself will say so
    if any(_bad_address(a) for a in addresses):
        raise ValueError(f"{key}: '{host}' points at the app server itself or a reserved address, which cannot be a data source.")


def check_file(path: str, key: str = "") -> Path:
    base = os.environ.get("LINEAGEIQ_FILES_DIR", "").strip()
    if not base:
        raise ValueError(f"{key or 'File'}: reading a metadata file is turned off in this deployment (no LINEAGEIQ_FILES_DIR).")
    root = Path(base).resolve()
    p = (root / path).resolve() if not Path(path).is_absolute() else Path(path).resolve()
    if root != p and root not in p.parents:
        raise ValueError(f"{key or 'File'}: the file must be inside {root}.")
    if p.suffix.lower() not in FILE_TYPES:
        raise ValueError(f"{key or 'File'}: only .csv and .json files can be read.")
    return p


def check(values: dict[str, str]) -> None:
    """Raise ValueError when connection settings reach for something a shared deployment does not allow."""
    if not restricted():
        return
    for k in FILE_KEYS:
        if values.get(k):
            check_file(values[k], k)
    for k in URL_KEYS:
        if values.get(k):
            _check_host(_host_of_url(values[k]), k)
    if values.get("ORACLE_DSN"):
        _check_host(_host_of_dsn(values["ORACLE_DSN"]), "ORACLE_DSN")
    if values.get("SRCDB_HOST"):
        _check_host(values["SRCDB_HOST"].strip(), "SRCDB_HOST")
