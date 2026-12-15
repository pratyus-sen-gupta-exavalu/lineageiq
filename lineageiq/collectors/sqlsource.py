"""Source-database collector for any SQL database SQLAlchemy can reach (PostgreSQL, MySQL, SQL Server, ...).

Reads tables, columns and keys with SQLAlchemy's inspector and returns them in the shape the Oracle collector
produces (oracle_tables / oracle_columns / oracle_keys), so the rest of the pipeline treats it as the source system.
"""

from __future__ import annotations

import pandas as pd

from ..config import Config

# engine id -> (label shown in the UI, SQLAlchemy driver name, pip package of the driver)
ENGINES: dict[str, tuple[str, str, str]] = {
    "postgresql": ("PostgreSQL", "postgresql+psycopg2", "psycopg2-binary"),
    "mysql": ("MySQL", "mysql+pymysql", "pymysql"),
    "mariadb": ("MariaDB", "mariadb+pymysql", "pymysql"),
    "mssql": ("SQL Server", "mssql+pyodbc", "pyodbc"),
    "snowflake": ("Snowflake", "snowflake", "snowflake-sqlalchemy"),
    "redshift": ("Amazon Redshift", "redshift+psycopg2", "sqlalchemy-redshift"),
    "db2": ("IBM Db2", "db2+ibm_db", "ibm_db_sa"),
    "teradata": ("Teradata", "teradatasql", "teradatasqlalchemy"),
    "trino": ("Trino", "trino", "trino"),
    "clickhouse": ("ClickHouse", "clickhouse+native", "clickhouse-sqlalchemy"),
    "hana": ("SAP HANA", "hana", "sqlalchemy-hana"),
    "vertica": ("Vertica", "vertica+vertica_python", "sqlalchemy-vertica-python"),
    "bigquery": ("Google BigQuery", "bigquery", "sqlalchemy-bigquery"),
}
OTHER_SQL = "other_sql"   # any database with an SQLAlchemy driver: given as a full URL


def label(engine: str) -> str:
    return ENGINES.get(engine, (engine,))[0]


def make_engine(v: dict[str, str]):
    """An SQLAlchemy engine from the form values (SRCDB_*). SRCDB_URL, when given, wins over the separate fields."""
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL

    if v.get("SRCDB_URL"):
        return create_engine(v["SRCDB_URL"])
    eng = v.get("SRCDB_ENGINE") or "postgresql"
    if eng == OTHER_SQL:
        raise ValueError("Give the full SQLAlchemy URL for this database, e.g. dialect+driver://user:password@host:port/database.")
    if eng not in ENGINES:
        raise ValueError(f"Unknown database type '{eng}'. Choose one of: {', '.join(ENGINES)}, or give a full SQLAlchemy URL.")
    query = {"driver": "ODBC Driver 18 for SQL Server", "TrustServerCertificate": "yes"} if eng == "mssql" else {}
    url = URL.create(ENGINES[eng][1], username=v.get("SRCDB_USER") or None, password=v.get("SRCDB_PASSWORD") or None,
                     host=v.get("SRCDB_HOST") or None, port=int(v["SRCDB_PORT"]) if v.get("SRCDB_PORT") else None,
                     database=v.get("SRCDB_DATABASE") or None, query=query)
    try:
        return create_engine(url)
    except ModuleNotFoundError as e:
        raise RuntimeError(f"The {label(eng)} driver is not installed: pip install {ENGINES[eng][2]}") from e


def test(v: dict[str, str]) -> str:
    from sqlalchemy import inspect

    eng = make_engine(v)
    with eng.connect():
        n = len(inspect(eng).get_schema_names())
    name = eng.dialect.name
    return f"Connected: {label(v.get('SRCDB_ENGINE') or name)}, {n} schema(s) visible."


class SqlSourceCollector:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    def collect(self) -> dict[str, pd.DataFrame]:
        from sqlalchemy import inspect

        eng = make_engine(self.cfg.srcdb_values())
        insp = inspect(eng)
        schemas = self.cfg.srcdb_schemas or [s for s in insp.get_schema_names() if s not in ("information_schema", "pg_catalog", "sys")]
        tables, cols, keys = [], [], []
        for sch in schemas:
            for kind, names in (("TABLE", insp.get_table_names(sch)), ("VIEW", insp.get_view_names(sch))):
                for t in names:
                    tables.append((sch, t, kind))
                    for c in insp.get_columns(t, sch):
                        cols.append((sch, t, c["name"], str(c["type"]), "Y" if c.get("nullable", True) else "N"))
                    if kind == "TABLE":
                        pk = insp.get_pk_constraint(t, sch) or {}
                        for c in pk.get("constrained_columns") or []:
                            keys.append((pk.get("name") or f"{t}_pk", "P", sch, t, c, None, None))
                        for fk in insp.get_foreign_keys(t, sch):
                            for c, rc in zip(fk["constrained_columns"], fk["referred_columns"]):
                                keys.append((fk.get("name") or f"{t}_fk", "R", sch, t, c, fk["referred_table"], rc))
        return {
            "oracle_tables": pd.DataFrame(tables, columns=["schema_name", "table_name", "object_type"]),
            "oracle_columns": pd.DataFrame(cols, columns=["schema_name", "table_name", "column_name", "data_type", "nullable"]),
            "oracle_keys": pd.DataFrame(keys, columns=["constraint_name", "constraint_type", "schema_name", "table_name", "column_name", "ref_table", "ref_column"]),
        }
