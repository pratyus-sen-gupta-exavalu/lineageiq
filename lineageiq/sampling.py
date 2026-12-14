"""Read small samples of column values and turn them into profiles (never storing raw values).

Samplers return a DataFrame of the requested columns. They run inside the customer's environment
and fail soft: a table that cannot be read gets no profile, so those columns fall back to
metadata-only matching.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Protocol

import pandas as pd

from . import schema as S
from .config import Config
from .stitch.profile import profile_values

_IDENT = re.compile(r"^[A-Za-z0-9_$#]+$")
DEFAULT_EXCLUDE = ("ssn", "password", "passwd", "pwd", "secret", "token", "card", "iban", "salary", "dob")


class Sampler(Protocol):
    def sample(self, system: str, table: str, columns: list[str], limit: int) -> pd.DataFrame: ...


def is_sensitive(column: str, patterns) -> bool:
    c = column.lower()
    return any(p and p.lower() in c for p in patterns)


class FrameSampler:
    """Samples from in-memory frames keyed by (system, table); used for demo and tests."""

    def __init__(self, frames: dict[tuple[str, str], pd.DataFrame]) -> None:
        self.frames = frames

    def sample(self, system, table, columns, limit):
        df = self.frames.get((system, table.lower() if system == "uc" else table))
        if df is None:
            return pd.DataFrame()
        keep = [c for c in columns if c in df.columns]
        return df[keep].head(limit)


class DatabricksSampler:
    def __init__(self, query) -> None:
        self.query = query

    def sample(self, system, table, columns, limit):
        if system != "uc" or not all(_IDENT.match(p) for p in table.split(".")):
            return pd.DataFrame()
        cols = ", ".join(f"`{c}`" for c in columns if _IDENT.match(c))
        try:
            return self.query(f"SELECT {cols} FROM {table} TABLESAMPLE ({int(limit)} ROWS)")
        except Exception:
            return pd.DataFrame()


class OracleSampler:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    def sample(self, system, table, columns, limit):
        if system != "oracle" or "." not in table:
            return pd.DataFrame()
        sch, tbl = table.split(".", 1)
        cols = [c for c in columns if _IDENT.match(c)]
        if not (_IDENT.match(sch) and _IDENT.match(tbl) and cols):
            return pd.DataFrame()
        try:
            import oracledb

            with oracledb.connect(user=self.cfg.oracle_user, password=self.cfg.oracle_password, dsn=self.cfg.oracle_dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute(f'SELECT {", ".join(cols)} FROM "{sch}"."{tbl}" FETCH FIRST {int(limit)} ROWS ONLY')
                    return pd.DataFrame(cur.fetchall(), columns=[d[0] for d in cur.description])
        except Exception:
            return pd.DataFrame()


class PowerBISampler:
    """DAX TOPN through the executeQueries API; needs Build permission on the semantic model."""

    def __init__(self, cfg: Config, workspace_by_dataset: dict[str, str]) -> None:
        self.cfg, self.ws = cfg, workspace_by_dataset

    def sample(self, system, table, columns, limit):
        if system != "pbi" or "/" not in table:
            return pd.DataFrame()
        ds, tbl = table.split("/", 1)
        try:
            import requests

            from .collectors.powerbi import PowerBICollector

            token = PowerBICollector(self.cfg)._token("https://analysis.windows.net/powerbi/.default")
            q = f"EVALUATE TOPN({int(limit)}, '{tbl.replace(chr(39), chr(39) * 2)}')"
            r = requests.post(
                f"https://api.powerbi.com/v1.0/myorg/groups/{self.ws[ds]}/datasets/{ds}/executeQueries",
                headers={"Authorization": f"Bearer {token}"},
                json={"queries": [{"query": q}], "serializerSettings": {"includeNulls": True}}, timeout=120)
            rows = r.json()["results"][0]["tables"][0]["rows"]
            df = pd.DataFrame(rows)
            df.columns = [re.sub(r"^.*\[(.*)\]$", r"\1", c) for c in df.columns]
            return df[[c for c in columns if c in df.columns]]
        except Exception:
            return pd.DataFrame()


def make_sampler(cfg: Config, store, tables: dict[str, pd.DataFrame]) -> Sampler:
    from .demo_data import demo_samples

    if cfg.mode == "demo":
        return FrameSampler(demo_samples())

    ds_ws = dict(zip(tables["pbi_dataset"].dataset_id, tables["pbi_dataset"].workspace_id))
    parts = {"uc": DatabricksSampler(store.query), "oracle": OracleSampler(cfg), "pbi": PowerBISampler(cfg, ds_ws)}

    class _Router:
        def sample(self, system, table, columns, limit):
            return parts[system].sample(system, table, columns, limit)

    return _Router()


def profile_estate(tables: dict[str, pd.DataFrame], sampler: Sampler, limit: int = 1000,
                   exclude=DEFAULT_EXCLUDE) -> pd.DataFrame:
    """Profile the columns of every table pair the matcher will compare."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    targets: list[tuple[str, str, str, list[tuple[str, str]]]] = []  # system, sample table, label, [(col, node)]

    ora = tables["oracle_columns"]
    uc = tables["uc_columns"]
    uc_by = {k.lower(): g for k, g in uc.groupby("table_fqn")}
    for m in tables["ingestion_mapping"].itertuples():
        if "." not in m.source_table:
            continue
        sch, tbl = m.source_table.upper().split(".", 1)
        g = ora[(ora.schema_name.str.upper() == sch) & (ora.table_name.str.upper() == tbl)]
        targets.append(("oracle", f"{sch}.{tbl}", f"{sch}.{tbl}",
                        [(c, S.oracle_col(sch, tbl, c)) for c in g.column_name]))
        t = m.target_table.lower()
        if t in uc_by:
            targets.append(("uc", t, t, [(c, S.uc_col(t, c)) for c in uc_by[t].column_name]))
    pc = tables["pbi_columns"]
    pc = pc[pc["is_measure"].astype(str).str.lower() != "true"]
    for t in tables["pbi_tables"].itertuples():
        if not isinstance(t.source_table, str) or not t.source_table:
            continue
        src = t.source_table.lower()
        if src in uc_by:
            targets.append(("uc", src, src, [(c, S.uc_col(src, c)) for c in uc_by[src].column_name]))
        g = pc[(pc.dataset_id == t.dataset_id) & (pc.table_name == t.table_name)]
        targets.append(("pbi", f"{t.dataset_id}/{t.table_name}", f"{t.dataset_id}/{t.table_name}",
                        [(c, S.pbi_col(t.dataset_id, t.table_name, c)) for c in g.column_name]))

    rows, seen = [], set()
    for system, table, label, cols in targets:
        cols = [(c, n) for c, n in cols if n not in seen and not is_sensitive(c, exclude)]
        if not cols:
            continue
        df = sampler.sample(system, table, [c for c, _ in cols], limit)
        for c, node in cols:
            if c not in df.columns:
                continue
            p = profile_values(df[c])
            if p:
                seen.add(node)
                rows.append({"column_node": node, "system": system, "table_name": label, "column_name": c,
                             **p, "sampled_at": now})
    return pd.DataFrame(rows, columns=S.TABLES["lineage_sample_profile"])


def profiles_from_df(df: pd.DataFrame) -> dict[str, dict]:
    return {r["column_node"]: r for r in df.to_dict("records")} if len(df) else {}
