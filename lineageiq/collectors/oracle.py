"""Oracle data-dictionary collector (needs `oracledb` and a read-only account)."""

from __future__ import annotations

import pandas as pd

from ..config import Config

_Q_TABLES = """
SELECT owner AS schema_name, table_name, 'TABLE' AS object_type FROM all_tables WHERE owner IN ({owners})
UNION ALL
SELECT owner, view_name, 'VIEW' FROM all_views WHERE owner IN ({owners})
"""
_Q_COLS = """
SELECT owner AS schema_name, table_name, column_name, data_type, nullable
FROM all_tab_columns WHERE owner IN ({owners})
"""
_Q_KEYS = """
SELECT c.constraint_name, c.constraint_type, c.owner AS schema_name, c.table_name, cc.column_name,
       r.table_name AS ref_table, rc.column_name AS ref_column
FROM all_constraints c
JOIN all_cons_columns cc ON cc.owner = c.owner AND cc.constraint_name = c.constraint_name
LEFT JOIN all_constraints r ON r.owner = c.r_owner AND r.constraint_name = c.r_constraint_name
LEFT JOIN all_cons_columns rc ON rc.owner = r.owner AND rc.constraint_name = r.constraint_name AND rc.position = cc.position
WHERE c.owner IN ({owners}) AND c.constraint_type IN ('P', 'R', 'U')
"""


class OracleCollector:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg

    def collect(self) -> dict[str, pd.DataFrame]:
        import oracledb

        owners = ", ".join(f":o{i}" for i, _ in enumerate(self.cfg.oracle_schemas))
        binds = {f"o{i}": s.upper() for i, s in enumerate(self.cfg.oracle_schemas)}
        out = {}
        with oracledb.connect(user=self.cfg.oracle_user, password=self.cfg.oracle_password, dsn=self.cfg.oracle_dsn) as conn:
            for name, q in (("oracle_tables", _Q_TABLES), ("oracle_columns", _Q_COLS), ("oracle_keys", _Q_KEYS)):
                with conn.cursor() as cur:
                    cur.execute(q.format(owners=owners), binds)
                    cols = [d[0].lower() for d in cur.description]
                    out[name] = pd.DataFrame(cur.fetchall(), columns=cols)
        return out
