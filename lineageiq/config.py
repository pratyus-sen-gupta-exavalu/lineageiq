"""Runtime configuration, read from environment variables (see app.yaml)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

try:  # local runs read secrets and settings from .env; real env vars (e.g. app.yaml) win
    from dotenv import load_dotenv

    load_dotenv(override=False)
except ImportError:
    pass

from . import secrets_box as _SB  # noqa: E402

for _k, _v in list(os.environ.items()):  # secrets saved encrypted in .env are plain inside the process
    if _v.startswith(_SB.PREFIX):
        try:
            os.environ[_k] = _SB.unseal(_v)
        except ValueError:
            os.environ.pop(_k, None)  # wrong or missing key: treated as not set; the connection test says why


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _json_env(name: str) -> dict:
    import json

    try:
        v = json.loads(os.environ.get(name, "") or "{}")
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {}


@dataclass
class Config:
    mode: str = field(default_factory=lambda: os.environ.get("LINEAGEIQ_MODE", "databricks"))  # demo | databricks
    # where saved lineages are stored (<catalog>.<schema>); blank store catalog = the Unity Catalog the lineage works in
    catalog: str = field(default_factory=lambda: os.environ.get("LINEAGEIQ_CATALOG", "main"))  # the connection's own catalog: nothing is stored in another one
    schema: str = field(default_factory=lambda: os.environ.get("LINEAGEIQ_SCHEMA", "lineage_metadata"))
    warehouse_id: str = field(default_factory=lambda: os.environ.get("DATABRICKS_WAREHOUSE_ID", ""))
    # one user of a shared deployment: their drafts and working tables are kept apart from everybody else's (set by gateway.py)
    owner: str = field(default_factory=lambda: "".join(ch for ch in os.environ.get("LINEAGEIQ_OWNER", "").lower() if ch.isalnum()))
    # LLM: mosaic | openai | gemini | heuristic
    llm_provider: str = field(default_factory=lambda: os.environ.get("LLM_PROVIDER", "heuristic"))
    llm_model: str = field(default_factory=lambda: os.environ.get("LLM_MODEL", ""))
    auto_threshold: float = field(default_factory=lambda: _f("AUTO_THRESHOLD", 0.90))
    review_threshold: float = field(default_factory=lambda: _f("REVIEW_THRESHOLD", 0.60))
    # Oracle (collector job only)
    oracle_dsn: str = field(default_factory=lambda: os.environ.get("ORACLE_DSN", ""))
    oracle_user: str = field(default_factory=lambda: os.environ.get("ORACLE_USER", ""))
    oracle_password: str = field(default_factory=lambda: os.environ.get("ORACLE_PASSWORD", ""))
    oracle_schemas: list[str] = field(
        default_factory=lambda: [s for s in os.environ.get("ORACLE_SCHEMAS", "").split(",") if s]
    )
    # any other source database (PostgreSQL, MySQL, SQL Server, ...) through SQLAlchemy, used when Oracle is not set
    srcdb_engine: str = field(default_factory=lambda: os.environ.get("SRCDB_ENGINE", ""))
    srcdb_url: str = field(default_factory=lambda: os.environ.get("SRCDB_URL", ""))
    srcdb_host: str = field(default_factory=lambda: os.environ.get("SRCDB_HOST", ""))
    srcdb_port: str = field(default_factory=lambda: os.environ.get("SRCDB_PORT", ""))
    srcdb_database: str = field(default_factory=lambda: os.environ.get("SRCDB_DATABASE", ""))
    srcdb_user: str = field(default_factory=lambda: os.environ.get("SRCDB_USER", ""))
    srcdb_password: str = field(default_factory=lambda: os.environ.get("SRCDB_PASSWORD", ""))
    srcdb_schemas: list[str] = field(default_factory=lambda: [s.strip() for s in os.environ.get("SRCDB_SCHEMAS", "").split(",") if s.strip()])
    # Power BI (service principal)
    pbi_tenant_id: str = field(default_factory=lambda: os.environ.get("PBI_TENANT_ID", ""))
    pbi_client_id: str = field(default_factory=lambda: os.environ.get("PBI_CLIENT_ID", ""))
    pbi_client_secret: str = field(default_factory=lambda: os.environ.get("PBI_CLIENT_SECRET", ""))
    # Power BI collector: native | extractor (the built-in extractor) | fabric
    pbi_collector: str = field(default_factory=lambda: os.environ.get("PBI_COLLECTOR", "native"))
    # Tableau (personal access token + Metadata API), or a metadata file exported from it
    tableau_server: str = field(default_factory=lambda: os.environ.get("TABLEAU_SERVER", ""))
    tableau_site: str = field(default_factory=lambda: os.environ.get("TABLEAU_SITE", ""))
    tableau_pat_name: str = field(default_factory=lambda: os.environ.get("TABLEAU_PAT_NAME", ""))
    tableau_pat_secret: str = field(default_factory=lambda: os.environ.get("TABLEAU_PAT_SECRET", ""))
    tableau_file: str = field(default_factory=lambda: os.environ.get("TABLEAU_FILE", ""))
    # any other BI / downstream tool, described in a metadata file (see collectors/bi_file.py)
    other_name: str = field(default_factory=lambda: os.environ.get("OTHER_SYSTEM_NAME", "") or "Other")
    other_file: str = field(default_factory=lambda: os.environ.get("OTHER_METADATA_FILE", ""))
    # how the other tool is read: "file" (a metadata file) or "microstrategy" (the built-in MicroStrategy extractor)
    other_collector: str = field(default_factory=lambda: os.environ.get("OTHER_COLLECTOR", "") or "file")
    mstr_url: str = field(default_factory=lambda: os.environ.get("MSTR_URL", ""))
    mstr_user: str = field(default_factory=lambda: os.environ.get("MSTR_USER", ""))
    mstr_password: str = field(default_factory=lambda: os.environ.get("MSTR_PASSWORD", ""))
    mstr_project: str = field(default_factory=lambda: os.environ.get("MSTR_PROJECT_ID", ""))
    mstr_login_mode: str = field(default_factory=lambda: os.environ.get("MSTR_LOGIN_MODE", "") or "1")
    pbi_workspaces: list[str] = field(
        default_factory=lambda: [s for s in os.environ.get("PBI_WORKSPACES", "").split(",") if s]
    )
    # the Unity Catalog the lineage works in: its information_schema and lineage are read (one per connection)
    uc_catalogs: list[str] = field(
        default_factory=lambda: [s for s in (os.environ.get("UC_CATALOGS") or os.environ.get("LINEAGEIQ_CATALOG", "main")).split(",") if s]
    )
    # only these schemas of the Unity Catalog are read (blank = all of them)
    uc_schemas: list[str] = field(default_factory=lambda: [s.strip() for s in os.environ.get("UC_SCHEMAS", "").split(",") if s.strip()])
    # sample-data matching (reads a few rows per column; off by default)
    sample_matching: bool = field(default_factory=lambda: os.environ.get("SAMPLE_MATCHING", "off").lower() in ("on", "true", "1"))
    sample_rows: int = field(default_factory=lambda: int(_f("SAMPLE_ROWS", 1000)))
    sample_exclude: list[str] = field(
        default_factory=lambda: [s for s in os.environ.get("SAMPLE_EXCLUDE", "").split(",") if s]
    )
    # parallel workers for reading/writing metadata tables
    workers: int = field(default_factory=lambda: int(_f("LINEAGEIQ_WORKERS", 4)))
    # export settings (Purview qualifiedName templates, Collibra asset-type ids): JSON string, see README
    export_config: dict = field(default_factory=lambda: _json_env("EXPORT_CONFIG"))

    @property
    def has_source(self) -> bool:
        """A source database is set up: Oracle, or another SQL database."""
        return bool(self.oracle_dsn or self.srcdb_url or self.srcdb_host)

    @property
    def source_name(self) -> str:
        """Name of the source system in the lineage: Oracle, or the label of the other database engine."""
        if self.oracle_dsn or not (self.srcdb_url or self.srcdb_host):
            return "Oracle"
        from .collectors.sqlsource import label

        eng = self.srcdb_engine if self.srcdb_engine not in ("", "other_sql") else (self.srcdb_url.split(":", 1)[0].split("+", 1)[0] if self.srcdb_url else "")
        return label(eng) if eng else "Database"

    def srcdb_values(self) -> dict[str, str]:
        return {"SRCDB_ENGINE": self.srcdb_engine, "SRCDB_URL": self.srcdb_url, "SRCDB_HOST": self.srcdb_host, "SRCDB_PORT": self.srcdb_port,
                "SRCDB_DATABASE": self.srcdb_database, "SRCDB_USER": self.srcdb_user, "SRCDB_PASSWORD": self.srcdb_password}
